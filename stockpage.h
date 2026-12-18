#pragma once

#include <QtCore/QJsonArray>
#include <QtCore/QJsonDocument>
#include <QtCore/QJsonObject>
#include <QtCore/QRegularExpression>
#include <QtCore/QStringList>
#include <QtCore/QTimer>
#include <QtGui/QHideEvent>
#include <QtGui/QKeyEvent>
#include <QtGui/QShowEvent>
#include <QtNetwork/QLocalSocket>
#include <QtWidgets/QCheckBox>
#include <QtWidgets/QGridLayout>
#include <QtWidgets/QLabel>
#include <QtWidgets/QPushButton>
#include <QtWidgets/QVBoxLayout>
#include <functional>

// The confirmation belongs to this page and this connection only. The
// controller performs its own checks again when the user confirms.
class Ft8StockPage final : public QWidget
{
public:
    explicit Ft8StockPage(QWidget *parent) : QWidget(parent)
    {
        setObjectName("k4StockPage");
        auto *layout = new QVBoxLayout(this);
        layout->setContentsMargins(0,0,0,0);
        layout->setSpacing(22);
        const auto label = [&](const QString &text, const QString &name) {
            auto *l = new QLabel(text,this);
            l->setObjectName(name);
            l->setTextFormat(Qt::PlainText);
            l->setWordWrap(true);
            layout->addWidget(l);
            return l;
        };
        title = label("Are you sure?","k4StockTitle");
        title->setStyleSheet("font:bold 28px sans-serif;color:#ffb69a;");
        warning = label("Uninstalling FT8/FT4 removes its Fn button and permanently deletes "
                        "the app’s logbook, saved login, ALLCALL and other support files from this K4.",
                        "k4StockWarning");
        warning->setStyleSheet("font:20px sans-serif;");
        exportHint = label("To keep your contacts, open Logbook and tap Export All before continuing.",
                           "k4StockExport");
        exportHint->setStyleSheet("font:bold 18px sans-serif;color:#ffd08d;");
        keep = label("Both displays will restart. Other apps, K4 settings, the Globe password and USB "
                     "exports stay on the radio or drive.","k4StockKeep");
        const auto button = [&](const QString &text, const QString &name) {
            auto *b = new QPushButton(text,this);
            b->setObjectName(name);
            b->setAutoDefault(false);
            b->setMinimumSize(150,52);
            return b;
        };
        // The choices are above the footer. A second tap at the original
        // confirmation position cannot select either outcome.
        choices = new QWidget(this);
        auto *options = new QGridLayout(choices);
        options->setContentsMargins(0,0,0,0);
        options->setHorizontalSpacing(20);
        options->setVerticalSpacing(16);
        removeUser = new QCheckBox("Remove k4user",choices);
        removeUser->setObjectName("k4StockRemoveUser");
        removeUser->setMinimumHeight(48);
        accountDetail = new QLabel(choices);
        accountDetail->setObjectName("k4StockAccountDetail");
        accountDetail->setWordWrap(true);
        accountDetail->setTextFormat(Qt::PlainText);
        options->addWidget(removeUser,0,0);
        options->addWidget(accountDetail,0,1);
        const auto addChoice = [&](int row, const QString &text, const QString &name,
                                   const QString &description, bool remove) {
            auto *b = button(text,name);
            b->setMinimumSize(196,68);
            b->setStyleSheet("QPushButton {min-height:56px;} QPushButton:enabled {border-color:#79dccc;}");
            auto *detail = new QLabel(description,choices);
            detail->setWordWrap(true);
            detail->setTextFormat(Qt::PlainText);
            options->addWidget(b,row,0);
            options->addWidget(detail,row,1);
            if (remove) { removeButton=b; removeDetail=detail; }
            else { keepButton=b; keepDetail=detail; }
            connect(b,&QPushButton::clicked,this,[this,remove] { submit(remove); });
        };
        addChoice(1,"Keep Fn Row","k4StockKeepRow",
                  "Leave the extra row available for other apps. It will be empty for now.",false);
        addChoice(2,"Remove Fn Row","k4StockRemoveRow",
                  "Remove the extra row and restore the stock Fn menu.",true);
        options->setColumnStretch(1,1);
        layout->addWidget(choices);
        layout->addStretch();
        status = label("","k4StockStatus");
        status->setMinimumHeight(54);
        auto *actions = new QHBoxLayout;
        cancel = button("Cancel","k4StockCancel");
        cancel->setDefault(true);
        cancel->setStyleSheet("QPushButton:enabled {background:#22536c;border-color:#79dccc;}");
        retry = button("Check Again","k4StockRetry");
        confirm = button("Yes, Uninstall FT8/FT4","k4StockConfirm");
        confirm->setStyleSheet("QPushButton:enabled {background:#8e382c;border-color:#f39379;color:white;}");
        // Avoid sharing a tap position with the Setup tab or the retry action.
        actions->addWidget(cancel);
        actions->addSpacing(18);
        actions->addWidget(retry);
        actions->addStretch();
        actions->addWidget(confirm);
        layout->addLayout(actions);
        connect(cancel,&QPushButton::clicked,this,[this] { if (!busy() && onCancel) onCancel(); });
        connect(retry,&QPushButton::clicked,this,[this] { prepare(); });
        connect(confirm,&QPushButton::clicked,this,[this] {
            if (!isVisible() || phase!=Ready || token.isEmpty() || !socket) return;
            updateState(ChooseRow, shared ? "This deletes the FT8/FT4 app, logbook, saved login and settings."
                                         : "Either choice uninstalls FT8/FT4 and permanently deletes its data. Cancel keeps everything.");
            cancel->setFocus();
        });
        timer.setSingleShot(true);
        connect(&timer,&QTimer::timeout,this,[this] { fail(); });
        updateState(Idle,{});
    }

    std::function<void()> onCancel, onBusyChanged;
    bool busy() const { return phase==Waiting || phase==Accepted; }

protected:
    void showEvent(QShowEvent *event) override
    {
        QWidget::showEvent(event);
        if (!busy()) prepare();
    }

    void hideEvent(QHideEvent *event) override
    {
        if (!busy()) {
            closeRequest();
            updateState(Idle,{});
        }
        QWidget::hideEvent(event);
    }

    void keyPressEvent(QKeyEvent *event) override
    {
        if (event->key()==Qt::Key_Escape || event->key()==Qt::Key_Return ||
            event->key()==Qt::Key_Enter) {
            if (!event->isAutoRepeat()) cancel->click();
            return;
        }
        QWidget::keyPressEvent(event);
    }

private:
    enum Phase { Idle, Checking, Ready, ChooseRow, Waiting, Accepted, Failed };

    void submit(bool remove)
    {
        if (!isVisible() || phase!=ChooseRow || token.isEmpty() || !socket || (shared && remove)) return;
        removeRow = remove;
        QJsonObject command{{"op","restore"},{"token",token},{"remove_row",removeRow}};
        const bool eraseUser = removeUser->isVisible() && removeUser->isEnabled() && removeUser->isChecked();
        if (eraseUser)
            command.insert("remove_user",true);
        token.clear();
        updateState(Waiting,"Requesting removal…");
        timer.start(eraseUser ? 60000 : 15000);
        send(command);
    }

    void updateState(Phase next, const QString &message)
    {
        const bool wasBusy = busy();
        phase = next;
        const bool choosing = phase==ChooseRow;
        cancel->setEnabled(!busy());
        confirm->setEnabled(phase==Ready);
        confirm->setVisible(!choosing && !busy());
        retry->setVisible(phase==Failed);
        title->setText(choosing ? (shared ? "Uninstall FT8/FT4 only?" : "Also remove the custom Fn row?") :
                       busy() ? "Removal requested" : "Are you sure?");
        warning->setVisible(!busy() && !choosing);
        exportHint->setVisible(!busy() && !choosing);
        keep->setVisible(!choosing);
        choices->setEnabled(choosing);
        choices->setVisible(choosing);
        status->setText(message);
        status->setStyleSheet(phase==Failed || phase==Ready || choosing ? "color:#ffb69a;" : "color:#78dfbc;");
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

    void fail(QString message={})
    {
        closeRequest();
        if (message.isEmpty()) {
            if (phase==Ready || phase==ChooseRow) message="Confirmation expired. Tap Check Again to continue.";
            else if (busy()) message="Could not verify removal. Check the displays before trying again.";
            else message="The removal service is unavailable. Tap Check Again to retry.";
        }
        updateState(Failed,message);
        cancel->setFocus();
    }

    void send(const QJsonObject &body)
    {
        const auto data = QJsonDocument(body).toJson(QJsonDocument::Compact)+'\n';
        if (socket->write(data)!=data.size()) fail();
    }

    void reply()
    {
        if (!socket->canReadLine()) {
            if (socket->bytesAvailable()>=socket->readBufferSize()) fail();
            return;
        }
        const auto response = QJsonDocument::fromJson(socket->readLine()).object();
        if (!response.value("ok").toBool()) {
            fail(response.value("text").toString());
            return;
        }
        if (phase==Checking) {
            shared=response.value("shared").toBool();
            const auto removable = response.value("account_removable");
            const auto reason = response.value("account_reason").toString();
            const bool eligible = !shared && removable.toBool() && reason.isEmpty();
            removeUser->setChecked(false);
            removeUser->setVisible(removable.isBool());
            accountDetail->setVisible(removable.isBool());
            removeUser->setEnabled(eligible);
            accountDetail->setText(eligible ? QStringLiteral("Delete the unused Linux service account and its private group.")
                : reason.isEmpty() ? QStringLiteral("The shared account must stay installed.") : reason);
            removeButton->setVisible(!shared);
            removeDetail->setVisible(!shared);
            keepButton->setText(shared ? "Uninstall FT8/FT4" : "Keep Fn Row");
            QStringList apps;
            for (const auto &app : response.value("apps").toArray()) {
                if (!app.toString().isEmpty()) apps.append(app.toString());
            }
            const QString otherApps = apps.isEmpty() ? QStringLiteral("other custom apps") : apps.join(", ");
            keepDetail->setText(shared
                ? QString("Remove the FT8/FT4 button. Keep the Fn row for %1 and preserve the shared k4user account.").arg(otherApps)
                : QStringLiteral("Leave the extra row available for other apps. It will be empty for now."));
            token = response.value("token").toString();
            if (!QRegularExpression("^[0-9a-f]{48}\\z").match(token).hasMatch() ||
                socket->bytesAvailable()) {
                fail();
                return;
            }
            timer.start(120000);
            updateState(Ready, shared
                ? QString("The Fn row is shared with %1. Only the FT8/FT4 app and its button can be removed.").arg(otherApps)
                : QStringLiteral("Next, choose whether to keep the custom Fn row. Reinstalling the app will not recover deleted data."));
        } else if (phase==Waiting) {
            closeRequest();
            updateState(Accepted,removeRow ? "Restoring the stock Fn menu. Please wait for both displays."
                                           : "Keeping the custom Fn row. Please wait for both displays.");
            // Allow recovery if the supervisor could not restart this display.
            timer.start(75000);
        } else fail();
    }

    void prepare()
    {
        if (busy() || !isVisible()) return;
        closeRequest();
        updateState(Checking,"Checking the K4…");
        cancel->setFocus();
        socket = new QLocalSocket(this);
        socket->setReadBufferSize(4096);
        connect(socket,&QLocalSocket::connected,this,[this] { send({{"op","prepare"}}); });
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
    QLabel *title,*status,*warning,*exportHint,*keep;
    QWidget *choices;
    bool removeRow = false, shared = false;
    QPushButton *removeButton, *keepButton;
    QCheckBox *removeUser;
    QLabel *removeDetail, *keepDetail, *accountDetail;
    QLocalSocket *socket = nullptr;
    QTimer timer;
    QString token;
};
