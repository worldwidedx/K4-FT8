#include "../stockpage.h"
#include <QtCore/QElapsedTimer>
#include <QtCore/QJsonArray>
#include <QtCore/QTemporaryDir>
#include <QtCore/QThread>
#include <QtNetwork/QLocalServer>
#include <QtWidgets/QApplication>

#define CHECK(expr) do { if (!(expr)) qFatal("Uninstall test failed at line %d: %s", __LINE__, #expr); } while (false)

static void until(std::function<bool()> condition)
{
    QElapsedTimer timer;
    timer.start();
    while (!condition() && timer.elapsed() < 3000) {
        QCoreApplication::processEvents();
        QThread::msleep(2);
    }
    CHECK(condition());
}

int main(int argc, char **argv)
{
    qputenv("QT_QPA_PLATFORM", "offscreen");
    QApplication app(argc, argv);
    QTemporaryDir dir;
    QLocalServer server;
    CHECK(dir.isValid() && server.listen(dir.filePath("uninstall.sock")));
    qputenv("K4_FT8_STOCK_SOCKET", server.fullServerName().toUtf8());
    bool shared = true;
    int connections = 0;
    QList<bool> removals;
    QObject::connect(&server, &QLocalServer::newConnection, &server, [&] {
        auto *peer = server.nextPendingConnection();
        const QString token = QString("%1").arg(++connections, 48, 16, QLatin1Char('0'));
        QObject::connect(peer, &QLocalSocket::disconnected, peer, &QObject::deleteLater);
        QObject::connect(peer, &QLocalSocket::readyRead, peer, [&, peer, token] {
            while (peer->canReadLine()) {
                const auto request = QJsonDocument::fromJson(peer->readLine()).object();
                QJsonObject reply{{"ok", true}};
                if (request.value("op") == "prepare") {
                    reply.insert("token", token);
                    reply.insert("shared", shared);
                    reply.insert("apps", shared ? QJsonArray{"Winlink"} : QJsonArray{});
                } else {
                    CHECK(request.value("op") == "restore" && request.value("token") == token);
                    CHECK(request.value("remove_row").isBool());
                    removals.append(request.value("remove_row").toBool());
                }
                peer->write(QJsonDocument(reply).toJson(QJsonDocument::Compact) + '\n');
            }
        });
    });

    const auto exercise = [&](bool anotherApp, bool cancel, bool removeRow) {
        shared = anotherApp;
        Ft8StockPage page(nullptr);
        page.resize(720, 490);
        page.onCancel = [&] { page.hide(); };
        const auto confirm = page.findChild<QPushButton *>("k4StockConfirm");
        const auto keep = page.findChild<QPushButton *>("k4StockKeepRow");
        const auto remove = page.findChild<QPushButton *>("k4StockRemoveRow");
        const auto back = page.findChild<QPushButton *>("k4StockCancel");
        const auto status = page.findChild<QLabel *>("k4StockStatus");
        CHECK(confirm && keep && remove && back && status);
        const auto before = removals.size();
        page.show();
        until([&] { return confirm->isVisible() && confirm->isEnabled(); });
        confirm->click();
        CHECK(!confirm->isVisible() && keep->isVisible() && keep->isEnabled());
        CHECK(remove->isVisible() == !anotherApp);
        if (anotherApp) {
            QString explanation;
            for (const auto label : page.findChildren<QLabel *>()) {
                if (label->isVisible()) explanation += label->text() + ' ';
            }
            CHECK(explanation.contains("Winlink"));
            CHECK(explanation.contains("k4user"));
            CHECK(keep->text().contains("FT8"));
            remove->click();
            CHECK(back->isEnabled() && keep->isVisible());
        }
        if (cancel) {
            back->click();
            CHECK(!page.isVisible());
        } else {
            (removeRow ? remove : keep)->click();
            until([&] { return status->text().contains("Please wait for both displays."); });
            CHECK(removals.size() == before + 1);
            CHECK(removals.back() == removeRow);
            CHECK(!back->isEnabled());
        }
    };

    exercise(true, true, false);
    exercise(true, false, false);
    exercise(false, false, true);
    exercise(false, false, false);
    CHECK(removals == QList<bool>({false, true, false}));
    qInfo("Offscreen shared and standalone uninstall confirmations passed.");
}
