#pragma once

#include <QtCore/QJsonDocument>
#include <QtCore/QJsonObject>
#include <QtCore/QRegularExpression>
#include <QtCore/QTimer>
#include <QtCore/QVersionNumber>
#include <QtGui/QHideEvent>
#include <QtGui/QKeyEvent>
#include <QtGui/QShowEvent>
#include <QtNetwork/QLocalSocket>
#include <QtWidgets/QLabel>
#include <QtWidgets/QPushButton>
#include <QtWidgets/QVBoxLayout>
#include <functional>

// Keep confirmation on the Setup surface. Only the installed controller
// inspects the drive, verifies the release and applies the confirmed update.
class Ft8UpdatePage final : public QWidget
{
public:
    explicit Ft8UpdatePage(QWidget *parent) : QWidget(parent)
    {
        setObjectName("k4UpdatePage");
        auto *layout = new QVBoxLayout(this);
        layout->setContentsMargins(0,0,0,0);
        layout->setSpacing(18);
        const auto label = [&](const QString &name,const QString &value = QString()) {
            auto *l = new QLabel(value,this);
            l->setObjectName(name);
            l->setTextFormat(Qt::PlainText);
            l->setWordWrap(true);
            layout->addWidget(l);
            return l;
        };
        title = label("k4UpdateTitle");
        title->setStyleSheet("font:bold 28px sans-serif;");
        versions = label("k4UpdateVersions");
        versions->setStyleSheet("font:bold 21px sans-serif;color:#78dfbc;");
        instructions = label("k4UpdateInstructions",
            "Use the front USB port only. The updater ignores the rear ports.\n\n"
            "Copy K4-FT8-Install.zip to the top level of a FAT32 drive without extracting it. "
            "Insert the drive and tap Check Again.");
        saved = label("k4UpdateSaved",
            "Your logbook, saved login, settings, calibrations and ALLCALL data stay on the K4.");
        warning = label("k4UpdateWarning");
        warning->setStyleSheet("font:bold 18px sans-serif;color:#ffd08d;");
        layout->addStretch();
        status = label("k4UpdateStatus");
        status->setMinimumHeight(64);
        const auto button = [&](const QString &name,const QString &text) {
            auto *b = new QPushButton(text,this);
            b->setObjectName(name);
            b->setAutoDefault(false);
            b->setMinimumSize(160,54);
            return b;
        };
        auto *actions = new QHBoxLayout;
        cancel = button("k4UpdateCancel","Cancel");
        cancel->setDefault(true);
        retry = button("k4UpdateRetry","Check Again");
        confirm = button("k4UpdateConfirm","Install Update");
        confirm->setStyleSheet("QPushButton:enabled {background:#22536c;border-color:#79dccc;}");
        actions->addWidget(cancel);
        actions->addSpacing(20);
        actions->addWidget(retry);
        // Leave the install target clear of the tab and Check Again, even on a double tap.
        actions->addStretch();
        actions->addWidget(confirm);
        layout->addLayout(actions);
        connect(cancel,&QPushButton::clicked,this,[this] { if (!busy() && onCancel) onCancel(); });
        connect(retry,&QPushButton::clicked,this,[this] { checkDrive(); });
        connect(confirm,&QPushButton::clicked,this,[this] {
            if (!isVisible() || phase!=Ready || token.isEmpty() || !socket) return;
            const QJsonObject request{{"op","apply_update"},{"token",token}};
            token.clear();
            setPhase(Waiting,restartDisplays ? "Verifying the update again…" : "Installing and verifying the update…");
            timer.start(restartDisplays ? 50000 : 95000);
            send(request);
        });
        timer.setSingleShot(true);
        connect(&timer,&QTimer::timeout,this,[this] { fail(); });
        setPhase(Idle,{});
    }

    std::function<void()> onCancel, onBusyChanged;
    bool busy() const { return phase==Waiting || phase==Accepted; }

protected:
    void showEvent(QShowEvent *event) override
    {
        QWidget::showEvent(event);
        if (!busy()) checkDrive();
    }

    void hideEvent(QHideEvent *event) override
    {
        if (!busy()) {
            closeRequest();
            setPhase(Idle,{});
        }
        QWidget::hideEvent(event);
    }

    void keyPressEvent(QKeyEvent *event) override
    {
        if (event->key()==Qt::Key_Escape || event->key()==Qt::Key_Return || event->key()==Qt::Key_Enter) {
            if (!event->isAutoRepeat()) cancel->click();
            return;
        }
        QWidget::keyPressEvent(event);
    }

private:
    enum Phase { Idle, Checking, Ready, Waiting, Accepted, Finished, Complete };

    void setPhase(Phase next,const QString &message)
    {
        const bool wasBusy = busy();
        phase = next;
        const bool offer = phase==Ready || busy();
        const bool complete = phase==Complete;
        title->setText(busy() ? "Updating FT8/FT4" : offer ? "Install this update?" :
                       complete ? "Update complete" : "FT8/FT4 update");
        versions->setVisible(!versions->text().isEmpty());
        instructions->setVisible(!offer && !complete);
        saved->setVisible(offer);
        warning->setVisible(offer);
        status->setText(message);
        cancel->setText(complete ? "Done" : "Cancel");
        cancel->setEnabled(!busy());
        retry->setVisible(phase==Finished || complete);
        retry->setEnabled(phase==Finished || complete);
        confirm->setVisible(phase==Ready);
        confirm->setEnabled(phase==Ready);
        if (wasBusy!=busy() && onBusyChanged) onBusyChanged();
    }

    void closeRequest()
    {
        token.clear();
        timer.stop();
        if (!socket) return;
        disconnect(socket,nullptr,this,nullptr);
        socket->abort();
        socket->deleteLater();
        socket = nullptr;
    }

    void fail(QString message = {})
    {
        closeRequest();
        if (message.isEmpty()) {
            if (phase==Ready) message="Confirmation expired. Tap Check Again to continue.";
            else if (busy()) message=restartDisplays ?
                "Could not confirm the update. Keep power on and wait for both displays before checking again." :
                "Could not confirm the update. Keep power on and check the installed version again.";
            else message="Could not check the USB drive. Tap Check Again to retry.";
        }
        setPhase(Finished,message);
        cancel->setFocus();
    }

    void send(const QJsonObject &body)
    {
        const auto data = QJsonDocument(body).toJson(QJsonDocument::Compact)+'\n';
        if (socket->write(data)!=data.size()) fail();
    }

    static QVersionNumber versionNumber(const QString &tag)
    {
        if (!QRegularExpression("^v[0-9]{1,6}\\.[0-9]{1,6}\\.[0-9]{1,6}(-beta)?\\z").match(tag).hasMatch())
            return {};
        return QVersionNumber::fromString(tag.mid(1));
    }

    bool describeRestart(const QJsonValue &value)
    {
        // Older helpers always restart both displays and omit the plan.
        const auto plan = value.toString();
        QString text;
        if (value.isUndefined()) text="Both displays will restart.";
        else if (plan=="none") text="No restart is needed. Both displays stay on.";
        else if (plan=="rx") text="Only the FT8/FT4 receiver will restart. Both displays stay on.";
        else if (plan=="audio") text="The FT8/FT4 audio controller and receiver will restart. Both displays stay on.";
        else if (plan=="displays") text="Only the two displays will restart.";
        else if (plan=="rx_displays") text="The FT8/FT4 receiver and both displays will restart.";
        else if (plan=="audio_displays") text="The FT8/FT4 audio controller, receiver and both displays will restart.";
        else return false;
        restartDisplays = value.isUndefined() || plan.endsWith("displays");
        warning->setText(text + (restartDisplays ?
            " Keep power on and leave the drive in place until both displays return." :
            " Keep power on and leave the drive in place until the update finishes."));
        return true;
    }

    void reply()
    {
        if (!socket->canReadLine()) {
            if (socket->bytesAvailable()>=socket->readBufferSize()) fail();
            return;
        }
        const auto response = QJsonDocument::fromJson(socket->readLine()).object();
        const auto current = response.value("current").toString();
        const auto installed = versionNumber(current);
        if (phase==Checking && !installed.isNull()) versions->setText("Installed   "+current);
        if (!response.value("ok").toBool()) {
            fail(response.value("text").toString().left(200));
            return;
        }
        if (phase==Checking) {
            const auto version = response.value("version").toString();
            const auto available = versionNumber(version);
            const bool stable = installed==available && current.endsWith("-beta") && !version.endsWith("-beta");
            token = response.value("token").toString();
            if (installed.isNull() || available.isNull() || !(available>installed || stable) ||
                !describeRestart(response.value("restart")) ||
                !QRegularExpression("^[0-9a-f]{48}\\z").match(token).hasMatch() || socket->bytesAvailable()) {
                fail("Could not verify a newer release. Check the installer and try again.");
                return;
            }
            offeredVersion=version;
            versions->setText("Installed   "+current+"       On USB   "+version);
            timer.start(90000);
            setPhase(Ready,"Tap Install Update to continue or Cancel to keep the installed version.");
            cancel->setFocus();
        } else if (phase==Waiting && !restartDisplays) {
            if (offeredVersion.isEmpty() || response.value("installed").toString()!=offeredVersion ||
                socket->bytesAvailable()) {
                fail();
                return;
            }
            closeRequest();
            versions->setText("Installed   "+offeredVersion);
            setPhase(Complete,"The update was verified. You can remove the USB drive.");
            cancel->setFocus();
        } else if (phase==Waiting) {
            closeRequest();
            setPhase(Accepted,"Update requested. Please wait for both displays to restart.");
            timer.start(140000);
        } else fail();
    }

    void checkDrive()
    {
        if (busy() || !isVisible()) return;
        closeRequest();
        offeredVersion.clear();
        versions->clear();
        setPhase(Checking,"Checking the front USB drive…");
        cancel->setFocus();
        socket = new QLocalSocket(this);
        socket->setReadBufferSize(4096);
        connect(socket,&QLocalSocket::connected,this,[this] { send({{"op","prepare_update"}}); });
        connect(socket,&QLocalSocket::readyRead,this,[this] { reply(); });
        connect(socket,&QLocalSocket::disconnected,this,[this] {
            if (socket->canReadLine()) reply();
            if (socket) fail();
        });
#if QT_VERSION >= QT_VERSION_CHECK(5,15,0)
        connect(socket,&QLocalSocket::errorOccurred,this,
#else
        connect(socket,static_cast<void (QLocalSocket::*)(QLocalSocket::LocalSocketError)>(
                    &QLocalSocket::error),this,
#endif
                [this](QLocalSocket::LocalSocketError error) {
            if (error!=QLocalSocket::PeerClosedError) fail();
        });
        timer.start(45000);
        socket->connectToServer(qEnvironmentVariable("K4_FT8_STOCK_SOCKET","/run/k4-ft8-test/stock.sock"));
    }

    Phase phase = Idle;
    QPushButton *confirm,*cancel,*retry;
    QLabel *title,*versions,*instructions,*saved,*warning,*status;
    QLocalSocket *socket = nullptr;
    QTimer timer;
    QString token,offeredVersion;
    bool restartDisplays = true;
};
