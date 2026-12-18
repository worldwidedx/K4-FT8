#include "../fnapp.h"
#include "../practicesettings.h"
#include <QtCore/QElapsedTimer>
#include <QtCore/QEventLoop>
#include <QtCore/QJsonArray>
#include <QtCore/QJsonDocument>
#include <QtCore/QJsonObject>
#include <QtCore/QPluginLoader>
#include <QtCore/QTemporaryDir>
#include <QtCore/QTimer>
#include <QtCore/QUuid>
#include <QtGui/QMouseEvent>
#include <QtNetwork/QLocalServer>
#include <QtNetwork/QLocalSocket>
#include <QtWidgets/QApplication>
#include <QtWidgets/QComboBox>
#include <QtWidgets/QLabel>
#include <QtWidgets/QLayout>
#include <QtWidgets/QPushButton>
#include <QtWidgets/QTableWidget>

#define CHECK(expr) do { if (!(expr)) qFatal("Ribbon test line %d: %s", __LINE__, #expr); } while (false)

static void waitMs(int ms)
{
    QEventLoop loop;
    QTimer::singleShot(ms, &loop, &QEventLoop::quit);
    loop.exec();
}

template<class Predicate>
static void until(Predicate ready)
{
    QElapsedTimer timer;
    timer.start();
    while (!ready() && timer.elapsed() < 3000) waitMs(5);
    CHECK(ready());
}

static void pressOrRelease(QWidget *key, QEvent::Type type)
{
    QMouseEvent event(type, key->rect().center(), Qt::LeftButton,
                      type == QEvent::MouseButtonPress ? Qt::LeftButton : Qt::NoButton, Qt::NoModifier);
    QApplication::sendEvent(key, &event);
    QApplication::processEvents();
}

static void checkRibbon(QWidget *page)
{
    QList<QRect> occupied;
    for (const auto name : {"k4Ft8Back", "k4Ft8Protocol", "k4Ft8ModeSwitch", "k4Ft8TxEnable",
                            "k4Ft8CqEven", "k4Ft8CqOdd", "k4Ft8Cq", "k4Ft8Band", "k4Ft8Setup"}) {
        auto *key = page->findChild<QWidget *>(name);
        CHECK(key && key->isVisible());
        const QRect bounds(key->mapTo(page, QPoint()), key->size());
        CHECK(page->rect().contains(bounds) && bounds.top() >= 16);
        CHECK(page->childAt(bounds.center()) == key);
        for (const QRect &other : occupied) CHECK(!other.intersects(bounds));
        occupied.append(bounds);
    }
    CHECK(occupied.first() == QRect(16, 16, 113, 54));
    CHECK(occupied.last() == QRect(page->width() - 16 - 113, 16, 113, 54));
    CHECK(occupied.at(7).right() < occupied.last().left());
    CHECK(page->layout()->contentsMargins().bottom() == 16);
}

int main(int argc, char **argv)
{
    qputenv("QT_QPA_PLATFORM", "offscreen");
    QApplication app(argc, argv);
    CHECK(argc == 2);
    QTemporaryDir temp;
    CHECK(temp.isValid());
    qputenv("K4_FT8_PRACTICE_SETTINGS", temp.filePath("settings.json").toUtf8());
    qunsetenv("K4_FT8_START_IN_PRACTICE");
    QString error;
    CHECK(Ft8PracticeSettings::merge("station", {{"call", "K1ABC"}, {"grid", "FN42"}}, error));
    const QJsonObject calibration{{"model", 1}, {"kind", "simulated"}, {"driveDb", -28.0},
                                  {"utc", "2026-01-01T12:00:00Z"}};
    CHECK(Ft8PracticeSettings::merge("practiceCalibrations", {{"20m", calibration}}, error));
    const QByteArray id = QUuid::createUuid().toByteArray(QUuid::Id128);
    for (const auto name : {"K4_FT8_SOCKET", "K4_FT8_TX_SOCKET", "K4_FT8_LOG_SOCKET",
                            "K4_FT8_AUTH_SOCKET", "K4_FT8_STOCK_SOCKET"})
        qputenv(name, QByteArray(name) + id);

    // Supply one offline channel and one decode so changes to receiver state
    // across Setup navigation, including unintended tune requests, are observable.
    QLocalServer rx, tx;
    CHECK(rx.listen(qEnvironmentVariable("K4_FT8_SOCKET")));
    CHECK(tx.listen(qEnvironmentVariable("K4_FT8_TX_SOCKET")));
    int tunes = 0;
    QObject::connect(&rx, &QLocalServer::newConnection, [&] {
        auto *peer = rx.nextPendingConnection();
        peer->write("{\"type\":\"status\",\"dial_hz\":14074000}\n"
                    "{\"type\":\"decode\",\"message\":\"CQ K1ABC FN42\",\"hz\":900}\n");
    });
    QObject::connect(&tx, &QLocalServer::newConnection, [&] {
        auto *peer = tx.nextPendingConnection();
        QObject::connect(peer, &QLocalSocket::readyRead, peer, [peer, &tunes] {
            while (peer->canReadLine()) {
                auto cmd = QJsonDocument::fromJson(peer->readLine()).object();
                if (cmd.value("op") != QLatin1String("ft8_tune")) continue;
                ++tunes;
                QJsonObject reply{{"type", "ft8_tune"}, {"request_id", cmd.value("request_id")},
                                  {"mode", "FT8"}, {"ok", true}, {"dial_hz", 14074000},
                                  {"bands", QJsonArray{QJsonObject{{"band", "20m"}, {"hz", 14074000}}}}};
                peer->write(QJsonDocument(reply).toJson(QJsonDocument::Compact) + '\n');
            }
        });
    });
    QPluginLoader loader(QString::fromLocal8Bit(argv[1]));
    auto *ft8 = qobject_cast<K4FnApp *>(loader.instance());
    if (!ft8) qFatal("Cannot load FT8 plugin: %s", qPrintable(loader.errorString()));
    QWidget panel;
    panel.resize(1024, 600);
    QWidget fn(&panel), row(&panel);
    QPushButton factory(&fn);
    factory.setFixedSize(113, 58);
    auto *key = qobject_cast<QPushButton *>(ft8->createButton(&fn, &row, &factory, 0));
    CHECK(key && key->text() == "FT8/FT4");
    panel.show();

    for (int entry = 1; entry <= 2; ++entry) {
        pressOrRelease(key, QEvent::MouseButtonPress);
        if (entry == 2) {
            waitMs(750); // Past the original SETUP hold threshold.
            auto *existing = panel.findChild<QWidget *>("k4Ft8Page");
            CHECK(existing && !existing->isVisible());
        }
        pressOrRelease(key, QEvent::MouseButtonRelease);
        auto *page = panel.findChild<QWidget *>("k4Ft8Page");
        CHECK(page && page->isVisible() && page->size() == panel.size());
        auto *setup = page->findChild<QWidget *>("k4PracticeSetup");
        CHECK(setup && !setup->isVisible());
        auto *band = page->findChild<QComboBox *>("k4Ft8Band");
        auto *table = page->findChild<QTableWidget *>("k4Ft8Decodes");
        CHECK(band && table);
        until([&]{ return tunes == entry && band->isEnabled() && table->rowCount() == 1; });
        table->selectRow(0);
        CHECK(band->currentData().toString() == "20m");
        checkRibbon(page);
        if (entry == 2) {
            page->findChild<QPushButton *>("k4Ft8ModeSwitch")->click();
            auto *txKey = page->findChild<QPushButton *>("k4Ft8TxEnable");
            txKey->click();
            QApplication::processEvents();
            CHECK(txKey->isChecked());
            CHECK(page->findChild<QLabel *>("k4Ft8Mode")->text() == "Transmit Enabled");
            checkRibbon(page);
        }
        auto *settings = page->findChild<QPushButton *>("k4Ft8Setup");
        CHECK(settings && settings->text() == "SETUP" && settings->isEnabled());
        settings->click();
        QApplication::processEvents();
        auto *close = setup->findChild<QPushButton *>("k4SetupBack");
        CHECK(setup->isVisible() && close && close->isVisible());
        const QRect closeBounds(close->mapTo(page, QPoint()), close->size());
        if (closeBounds != QRect(16, 16, 113, 54)) qFatal("Setup Back geometry is %d,%d %dx%d",
            closeBounds.x(), closeBounds.y(), closeBounds.width(), closeBounds.height());
        close->click();
        QApplication::processEvents();
        CHECK(page->isVisible() && !setup->isVisible() && tunes == entry);
        CHECK(band->currentData().toString() == "20m" && table->currentRow() == 0);
        if (entry == 2) {
            panel.resize(1280, 720);
            QApplication::processEvents();
            CHECK(page->size() == panel.size());
            checkRibbon(page);
        }
        page->findChild<QPushButton *>("k4Ft8Back")->click();
        CHECK(!page->isVisible() && fn.isVisible());
    }
    qInfo("FT8 Fn launch, Setup navigation and touch ribbon checks passed.");
}
