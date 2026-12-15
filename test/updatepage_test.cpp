#include "../practicesetup.h"
#include <QtCore/QPointer>
#include <QtCore/QTemporaryDir>
#include <QtCore/QThread>
#include <QtNetwork/QLocalServer>
#include <QtWidgets/QApplication>

// A local protocol double. No radio, mounted drive, update package or services.
#define CHECK(expr) do { if (!(expr)) qFatal("USB Setup test failed at line %d",__LINE__); } while (false)

static void until(std::function<bool()> predicate)
{
    QElapsedTimer timer;
    timer.start();
    while (!predicate() && timer.elapsed()<3000) {
        QCoreApplication::processEvents();
        QThread::msleep(2);
    }
    CHECK(predicate());
}

int main(int argc,char **argv)
{
    qputenv("QT_QPA_PLATFORM","offscreen");
    QApplication app(argc,argv);
    QTemporaryDir dir;
    CHECK(dir.isValid());
    const auto path=dir.filePath("mock.sock");
    qputenv("K4_FT8_STOCK_SOCKET",path.toUtf8());
    qputenv("K4_FT8_PRACTICE_SETTINGS",dir.filePath("station.json").toUtf8());
    QLocalServer server;
    CHECK(server.listen(path));
    enum { Missing, Current, Older, Invalid, BadToken, Hold, Ready, Refuse, Apply } behavior=Missing;
    int checks=0,applies=0;
    QJsonValue restart(QJsonValue::Undefined);
    QPointer<QLocalSocket> pending;
    QObject::connect(&server,&QLocalServer::newConnection,&server,[&] {
        auto *peer=server.nextPendingConnection();
        QObject::connect(peer,&QLocalSocket::disconnected,peer,&QObject::deleteLater);
        QObject::connect(peer,&QLocalSocket::readyRead,peer,[&,peer] {
            while (peer->canReadLine()) {
                const auto request=QJsonDocument::fromJson(peer->readLine()).object();
                const auto op=request.value("op").toString();
                QJsonObject reply{{"ok",true}};
                if (op=="prepare_update") {
                    CHECK(request.size()==1 && !peer->property("token").isValid());
                    const auto id=QString("%1").arg(++checks,48,16,QLatin1Char('0'));
                    peer->setProperty("token",id);
                    pending=peer;
                    if (behavior==Hold) return;
                    reply.insert("current",behavior==Missing ? "v0.1.3-beta" : "v0.1.9-beta");
                    if (behavior==Missing || behavior==Current) {
                        reply.insert("ok",false);
                        reply.insert("text",behavior==Missing ? "Insert one FAT32 flash drive in the front USB port."
                                                              : "Already up to date.");
                    } else {
                        reply.insert("version",behavior==Older ? "v0.1.8-beta" :
                                               behavior==Invalid ? "unknown" : "v0.1.10-beta");
                        reply.insert("token",behavior==BadToken ? "invalid" : id);
                        reply.insert("restart",restart);
                    }
                } else {
                    CHECK(op=="apply_update" && request.size()==2);
                    CHECK(peer==pending && request.value("token").toString()==peer->property("token").toString());
                    CHECK(behavior==Refuse || behavior==Apply);
                    ++applies;
                    if (behavior==Refuse) reply={{"ok",false},{"text","Disable TX before updating."}};
                    else return; // Hold the reply to check navigation while waiting.
                }
                peer->write(QJsonDocument(reply).toJson(QJsonDocument::Compact)+'\n');
                if (!reply.value("ok").toBool()) peer->disconnectFromServer();
            }
        });
    });

    QWidget root;
    root.resize(1024,600);
    Ft8PracticeSetup setup(&root,[] { return 14074000LL; },[] {});
    root.show();
    setup.openMenu();
    const auto key=[&](const QString &name) {
        auto *b=setup.findChild<QPushButton *>(name);
        CHECK(b);
        return b;
    };
    const auto tap=[&](const QString &name) {
        auto *b=key(name);
        CHECK(b->isVisible() && b->isEnabled());
        b->click();
        app.processEvents();
    };
    const auto label=[&](const QString &name) {
        auto *l=setup.findChild<QLabel *>(name);
        CHECK(l);
        return l;
    };
    const auto region=[&](QWidget *widget) { return QRect(widget->mapTo(&root,QPoint()),widget->size()); };
    const auto snapshot=[&](const QString &name) {
        app.processEvents();
        for (auto *b : setup.findChildren<QPushButton *>()) {
            if (!b->isVisible()) continue;
            CHECK(b->height()>=40 && b->width()>=54 && root.rect().contains(region(b)));
            CHECK(b->fontMetrics().horizontalAdvance(b->text())+20<=b->width());
        }
        const auto folder=qEnvironmentVariable("K4_UPDATE_TEST_DIR");
        if (!folder.isEmpty()) CHECK(root.grab().save(folder+"/"+name+".png"));
    };
    auto *confirm=key("k4UpdateConfirm");
    auto *cancel=key("k4UpdateCancel");
    auto *retry=key("k4UpdateRetry");
    auto *status=label("k4UpdateStatus");
    auto *versions=label("k4UpdateVersions");
    auto *warning=label("k4UpdateWarning");
    CHECK(!checks && !applies && !confirm->isEnabled());
    CHECK(key("k4SetupUpdate")->text()=="Update from Front USB");
    tap("k4SetupUpdate");
    until([&] { return retry->isVisible(); });
    CHECK(status->text().contains("front USB port") && versions->text().contains("v0.1.3-beta"));
    CHECK(label("k4UpdateInstructions")->text().contains("K4-FT8-Install.zip"));
    CHECK(label("k4UpdateInstructions")->text().contains("front USB port only"));
    CHECK(label("k4UpdateInstructions")->text().contains("rear ports"));
    CHECK(!confirm->isVisible() && !confirm->isEnabled() && cancel->hasFocus());
    CHECK(region(key("k4SetupUpdate")).bottom()<region(key("k4SetupStock")).top());
    snapshot("missing");
    for (auto scenario : {Current,Older,Invalid,BadToken}) {
        behavior=scenario;
        tap("k4UpdateRetry");
        until([&] { return retry->isVisible(); });
        CHECK(!confirm->isEnabled() && !applies);
        if (scenario==Current) CHECK(status->text()=="Already up to date.");
    }
    behavior=Hold;
    tap("k4UpdateRetry");
    until([&] { return pending && checks==6; });
    CHECK(!confirm->isEnabled());
    tap("k4SetupSequence");
    until([&] { return pending.isNull(); });
    behavior=Ready;
    tap("k4SetupUpdate");
    until([&] { return confirm->isEnabled(); });
    tap("k4SetupUpdate");
    CHECK(checks==7 && !applies && cancel->hasFocus() && cancel->isDefault() && !confirm->isDefault());
    CHECK(versions->text().contains("v0.1.9-beta") && versions->text().contains("v0.1.10-beta"));
    CHECK(warning->text().contains("Both displays will restart"));
    CHECK(!region(confirm).intersects(region(key("k4SetupUpdate"))));
    setup.setLive(true);
    CHECK(label("k4SetupMode")->text()=="USB UPDATE");
    snapshot("ready");
    tap("k4UpdateCancel");
    until([&] { return pending.isNull(); });
    CHECK(!applies && key("k4SetupStation")->isChecked() && !confirm->isEnabled());
    tap("k4SetupUpdate");
    until([&] { return confirm->isEnabled(); });
    QKeyEvent enter(QEvent::KeyPress,Qt::Key_Return,Qt::NoModifier);
    QApplication::sendEvent(cancel,&enter);
    until([&] { return pending.isNull(); });
    CHECK(!applies && key("k4SetupStation")->isChecked());
    tap("k4SetupUpdate");
    until([&] { return confirm->isEnabled(); });
    tap("k4SetupBack");
    until([&] { return pending.isNull(); });
    CHECK(!applies && !setup.isVisible());
    setup.openMenu();
    tap("k4SetupUpdate");
    until([&] { return confirm->isEnabled(); });
    pending->disconnectFromServer();
    until([&] { return retry->isVisible(); });
    CHECK(!applies && !confirm->isEnabled());
    const auto oldRetry=region(retry);
    behavior=Refuse;
    tap("k4UpdateRetry");
    until([&] { return confirm->isEnabled(); });
    CHECK(!region(confirm).intersects(oldRetry));
    tap("k4UpdateConfirm");
    until([&] { return retry->isVisible(); });
    CHECK(applies==1 && status->text()=="Disable TX before updating.");
    CHECK(cancel->isEnabled() && key("k4SetupBack")->isEnabled());
    behavior=Ready;
    for (const auto &invalid : {QJsonValue("other"), QJsonValue(false), QJsonValue(QJsonValue::Null)}) {
        restart=invalid;
        tap("k4UpdateRetry");
        until([&] { return retry->isVisible(); });
        CHECK(!confirm->isEnabled() && applies==1);
    }
    behavior=Apply;
    const auto submit=[&] {
        const int before=applies;
        tap("k4UpdateConfirm");
        confirm->click();
        until([&] { return applies==before+1; });
        CHECK(!key("k4SetupBack")->isEnabled() && !key("k4SetupStock")->isEnabled());
        CHECK(!confirm->isEnabled() && !cancel->isEnabled());
    };
    restart="rx";
    for (const auto &response : {QByteArray("{\"ok\":true}\n"),
                                 QByteArray("{\"ok\":true,\"installed\":\"v0.1.9-beta\"}\n"),
                                 QByteArray()}) {
        tap("k4UpdateRetry");
        until([&] { return confirm->isEnabled(); });
        submit();
        if (!response.isEmpty()) pending->write(response);
        pending->disconnectFromServer();
        until([&] { return retry->isVisible(); });
        CHECK(status->text().contains("Could not confirm") && cancel->text()=="Cancel");
        CHECK(!status->text().contains("displays") && key("k4SetupBack")->isEnabled());
    }
    for (QString plan : {"none","rx","audio"}) {
        restart=plan;
        tap("k4UpdateRetry");
        until([&] { return confirm->isEnabled(); });
        CHECK(warning->text().contains("Both displays stay on"));
        CHECK(warning->text().contains("receiver")==(plan!="none"));
        CHECK(warning->text().contains("audio controller")==(plan=="audio"));
        if (plan=="rx") snapshot("receiver");
        submit();
        pending->write("{\"ok\":true,\"installed\":\"v0.1.10-beta\"}\n");
        pending->disconnectFromServer();
        until([&] { return retry->isVisible(); });
        CHECK(versions->text()=="Installed   v0.1.10-beta");
        CHECK(cancel->isEnabled() && cancel->text()=="Done" && cancel->hasFocus());
        CHECK(status->text().contains("remove the USB drive") && !warning->isVisible());
        CHECK(retry->isEnabled() && key("k4SetupBack")->isEnabled() && key("k4SetupLogbook")->isEnabled());
        if (plan=="audio") snapshot("complete");
    }
    tap("k4UpdateCancel");
    CHECK(key("k4SetupStation")->isChecked());
    for (QString plan : {"displays","rx_displays","audio_displays"}) {
        restart=plan;
        tap("k4SetupUpdate");
        until([&] { return confirm->isEnabled(); });
        CHECK(cancel->text()=="Cancel" && warning->text().contains("displays will restart"));
        CHECK(warning->text().contains("receiver")==(plan!="displays"));
        CHECK(warning->text().contains("audio controller")==(plan=="audio_displays"));
        tap("k4UpdateCancel");
        until([&] { return pending.isNull(); });
    }
    restart=QJsonValue::Undefined;
    tap("k4SetupUpdate");
    until([&] { return confirm->isEnabled(); });
    submit();
    pending->write("{\"ok\":true}\n");
    pending->disconnectFromServer();
    until([&] { return status->text().contains("restart"); });
    setup.liveStatus(true,false,Ft8CalibrationState::Unknown,"","",0);
    CHECK(!key("k4SetupBack")->isEnabled() && !key("k4SetupStation")->isEnabled());
    CHECK(!cancel->isEnabled() && !confirm->isEnabled() && applies==8);
    snapshot("accepted");
    CHECK(!QFile::exists(Ft8PracticeSettings::settingsPath()));
    qInfo("Offscreen USB update checks passed for 1024x600 Setup, confirmations, errors and restart.");
}
