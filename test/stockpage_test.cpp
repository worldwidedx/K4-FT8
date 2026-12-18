#include "../practicesetup.h"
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
    qputenv("K4_FT8_PRACTICE_SETTINGS", dir.filePath("settings.json").toUtf8());
    bool shared = true;
    QJsonValue removable;
    int connections = 0;
    QList<bool> removals;
    QList<bool> accountRemovals;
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
                    reply.insert("account_removable", removable);
                    if (removable.isBool() && !removable.toBool())
                        reply.insert("account_reason", shared ? "Winlink uses k4user." : "Keyboard/MIDI mapper uses k4user.");
                } else {
                    CHECK(request.value("op") == "restore" && request.value("token") == token);
                    CHECK(request.value("remove_row").isBool());
                    removals.append(request.value("remove_row").toBool());
                    if (request.contains("remove_user"))
                        CHECK(request.value("remove_user") == QJsonValue(true));
                    accountRemovals.append(request.contains("remove_user"));
                }
                peer->write(QJsonDocument(reply).toJson(QJsonDocument::Compact) + '\n');
            }
        });
    });

    enum AccountChoice { LegacyService, InUse, KeepAccount, RemoveAccount };
    const auto exercise = [&](bool anotherApp, bool cancel, bool removeRow, AccountChoice choice) {
        shared = anotherApp;
        removable = choice == LegacyService ? QJsonValue(QJsonValue::Undefined) : QJsonValue(choice != InUse);
        QWidget screen;
        screen.resize(1024,600);
        Ft8PracticeSetup setup(&screen,[] { return 14074000LL; },[] {});
        screen.show();
        setup.openMenu();
        auto *navigation = setup.findChild<QPushButton *>("k4SetupStock");
        auto *stock = setup.findChild<QWidget *>("k4StockPage");
        CHECK(navigation && stock);
        auto &page = *stock;
        const auto confirm = page.findChild<QPushButton *>("k4StockConfirm");
        const auto keep = page.findChild<QPushButton *>("k4StockKeepRow");
        const auto remove = page.findChild<QPushButton *>("k4StockRemoveRow");
        const auto back = page.findChild<QPushButton *>("k4StockCancel");
        const auto status = page.findChild<QLabel *>("k4StockStatus");
        const auto user = page.findChild<QCheckBox *>("k4StockRemoveUser");
        const auto reason = page.findChild<QLabel *>("k4StockAccountDetail");
        CHECK(confirm && keep && remove && back && status && user && reason);
        const auto before = removals.size();
        navigation->click();
        until([&] { return confirm->isVisible() && confirm->isEnabled(); });
        confirm->click();
        CHECK(!confirm->isVisible() && keep->isVisible() && keep->isEnabled());
        CHECK(remove->isVisible() == !anotherApp);
        CHECK(user->isVisible() == (choice != LegacyService) && !user->isChecked());
        if (choice != LegacyService) {
            CHECK(user->height() >= 44 && screen.rect().contains(QRect(user->mapTo(&screen,QPoint()),user->size())));
            CHECK(screen.rect().contains(QRect(back->mapTo(&screen,QPoint()),back->size())));
            CHECK(user->isEnabled() == (choice != InUse));
            if (choice == RemoveAccount) {
                user->click();
                CHECK(user->isChecked());
            } else if (choice == InUse) {
                CHECK(reason->text().contains(anotherApp ? "Winlink" : "mapper"));
                user->click();
                CHECK(!user->isChecked());
            }
        }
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
            navigation->click();
            until([&] { return confirm->isEnabled(); });
            confirm->click();
            CHECK(!user->isChecked());
            back->click();
            CHECK(removals.size() == before);
        } else {
            (removeRow ? remove : keep)->click();
            until([&] { return status->text().contains("Please wait for both displays."); });
            CHECK(removals.size() == before + 1);
            CHECK(removals.back() == removeRow);
            CHECK(accountRemovals.back() == (choice == RemoveAccount));
            CHECK(!back->isEnabled());
        }
    };

    exercise(true, true, false, InUse);
    exercise(true, false, false, InUse);
    exercise(false, false, true, InUse);
    exercise(false, false, true, KeepAccount);
    exercise(false, true, false, RemoveAccount);
    exercise(false, false, true, RemoveAccount);
    exercise(false, false, false, RemoveAccount);
    exercise(false, false, false, LegacyService);
    CHECK(removals == QList<bool>({false, true, true, true, false, false}));
    qInfo("Offscreen Fn row and optional k4user removal confirmations passed.");
}
