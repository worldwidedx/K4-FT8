#pragma once

#include <QtCore/QCryptographicHash>
#include <QtCore/QJsonDocument>
#include <QtCore/QJsonObject>
#include <QtCore/QTimer>
#include <QtGui/QHideEvent>
#include <QtGui/QShowEvent>
#include <QtNetwork/QLocalSocket>
#include <QtWidgets/QLabel>
#include <QtWidgets/QLineEdit>
#include <QtWidgets/QPushButton>
#include <QtWidgets/QVBoxLayout>
#include <array>

// Keep the app's login separate from station settings and the stock Globe UI.
// The service reports whether a password is saved, never its value or digest.
class Ft8PasswordPage final : public QWidget
{
public:
    explicit Ft8PasswordPage(QWidget *parent) : QWidget(parent)
    {
        setObjectName("k4PasswordPage");
        auto *layout = new QVBoxLayout(this);
        layout->setContentsMargins(0,0,0,0);
        layout->setSpacing(7);
        auto *header = new QHBoxLayout;
        auto *title = label("K4 remote password","k4PasswordTitle");
        title->setStyleSheet("font:bold 22px sans-serif;");
        header->addWidget(title);
        header->addStretch();
        state = label("","k4PasswordState");
        header->addWidget(state);
        layout->addLayout(header);
        auto *help = label("Use your Globe password. FT8/FT4 saves its own login across reboots.","");
        help->setWordWrap(true);
        layout->addWidget(help);

        auto *field = new QHBoxLayout;
        password = new QLineEdit(this);
        password->setObjectName("k4PasswordInput");
        password->setEchoMode(QLineEdit::Password);
        password->setInputMethodHints(Qt::ImhHiddenText | Qt::ImhSensitiveData |
                                      Qt::ImhNoPredictiveText | Qt::ImhNoAutoUppercase);
        password->setContextMenuPolicy(Qt::NoContextMenu);
        password->setDragEnabled(false);
        field->addWidget(password,1);
        clear = button("Clear","k4PasswordClear");
        field->addWidget(clear);
        layout->addLayout(field);
        connect(clear,&QPushButton::clicked,this,[this] { resetField(); });
        connect(password,&QLineEdit::textChanged,this,[this] { updateActions(); });
        connect(password,&QLineEdit::returnPressed,this,[this] { savePassword(); });

        keyboard = new QWidget(this);
        auto *rows = new QVBoxLayout(keyboard);
        rows->setContentsMargins(0,0,0,0);
        rows->setSpacing(6);
        for (int row=0; row<4; ++row) {
            auto *line = new QHBoxLayout;
            line->setSpacing(5);
            for (int col=0; col<10; ++col) {
                const int index = row*10+col;
                auto *key = keys[index] = button("","k4PasswordKey"+QString::number(index));
                line->addWidget(key,1);
                connect(key,&QPushButton::clicked,this,[this,key] {
                    password->insert(key->property("character").toString());
                });
            }
            rows->addLayout(line);
        }
        auto *special = new QHBoxLayout;
        special->setSpacing(5);
        caps = button("Caps","k4PasswordCaps");
        caps->setCheckable(true);
        symbols = button("Symbols","k4PasswordSymbols");
        symbols->setCheckable(true);
        auto *space = button("Space","k4PasswordSpace");
        auto *erase = button("Backspace","k4PasswordErase");
        erase->setAutoRepeat(true);
        special->addWidget(caps,2);
        special->addWidget(symbols,2);
        special->addWidget(space,4);
        special->addWidget(erase,3);
        rows->addLayout(special);
        layout->addWidget(keyboard);
        connect(caps,&QPushButton::toggled,this,[this] { showKeys(); });
        connect(symbols,&QPushButton::toggled,this,[this] { showKeys(); });
        connect(space,&QPushButton::clicked,this,[this] { password->insert(" "); });
        connect(erase,&QPushButton::clicked,password,&QLineEdit::backspace);
        showKeys();

        status = label("","k4PasswordStatus");
        status->setWordWrap(true);
        status->setMinimumHeight(48);
        layout->addWidget(status);
        layout->addStretch();
        auto *actions = new QHBoxLayout;
        save = button("Save","k4PasswordSave");
        retry = button("Retry","k4PasswordRetry");
        forget = button("Forget","k4PasswordForget");
        confirm = button("Forget Password","k4PasswordConfirm");
        keep = button("Keep Password","k4PasswordKeep");
        confirm->setStyleSheet("background:#8e382c;border-color:#f39379;color:white;");
        keep->setStyleSheet("background:#22536c;border-color:#79dccc;");
        // A second tap at the Forget position retains the login.
        actions->addWidget(save);
        actions->addWidget(retry);
        actions->addWidget(confirm);
        actions->addStretch();
        actions->addWidget(forget);
        actions->addWidget(keep);
        layout->addLayout(actions);
        connect(save,&QPushButton::clicked,this,[this] { savePassword(); });
        connect(retry,&QPushButton::clicked,this,[this] { request("status"); });
        connect(forget,&QPushButton::clicked,this,[this] {
            resetField();
            confirming = true;
            status->setText("Forget the FT8/FT4 login on this K4? The Globe password will stay unchanged.");
            updateActions();
        });
        connect(keep,&QPushButton::clicked,this,[this] { request("status"); });
        connect(confirm,&QPushButton::clicked,this,[this] { request("forget"); });
        updateActions();
    }

protected:
    void showEvent(QShowEvent *event) override
    {
        QWidget::showEvent(event);
        if (!socket) request("status");
    }

    void hideEvent(QHideEvent *event) override
    {
        resetField();
        caps->setChecked(false);
        symbols->setChecked(false);
        confirming = false;
        QWidget::hideEvent(event);
    }

private:
    QLabel *label(const QString &text,const QString &name)
    {
        auto *l = new QLabel(text,this);
        l->setObjectName(name);
        l->setTextFormat(Qt::PlainText);
        return l;
    }

    QPushButton *button(const QString &text,const QString &name)
    {
        auto *b = new QPushButton(text,this);
        b->setObjectName(name);
        b->setFocusPolicy(Qt::NoFocus);
        return b;
    }

    void showKeys()
    {
        const bool punctuation = symbols->isChecked();
        const QStringList rows = punctuation
            ? QStringList{"`~!@#$%^","&*()_-+=","[]{}|\\:;","'\",.<>/?"}
            : QStringList{"1234567890","qwertyuiop","asdfghjkl/","zxcvbnm.-_"};
        caps->setEnabled(!punctuation);
        symbols->setText(punctuation ? "Letters" : "Symbols");
        for (int i=0; i<40; ++i) {
            auto *key = keys[i];
            const auto row = rows.at(i/10);
            key->setVisible(i%10 < row.size());
            if (i%10 >= row.size()) continue;
            QString ch(row.at(i%10));
            if (caps->isChecked()) ch=ch.toUpper();
            key->setProperty("character",ch);
            key->setText(ch=="&" ? "&&" : ch);
        }
    }

    void resetField()
    {
        // setText also drops the edit history.
        password->setText(QString());
    }

    void updateActions()
    {
        const bool editable = available && !socket && !confirming;
        password->setEnabled(editable);
        clear->setEnabled(editable && !password->text().isEmpty());
        keyboard->setEnabled(editable);
        save->setVisible(!confirming && available);
        save->setText(saved ? "Replace Password" : "Save Password");
        save->setEnabled(editable && !password->text().isEmpty());
        retry->setVisible(!available && !socket);
        forget->setVisible(!confirming && available && saved);
        forget->setEnabled(editable);
        confirm->setVisible(confirming);
        keep->setVisible(confirming);
    }

    void savePassword()
    {
        if (!save->isEnabled() || socket || confirming) return;
        QByteArray entered = password->text().toUtf8();
        if (entered.isEmpty()) return;
        const auto digest = QCryptographicHash::hash(entered,QCryptographicHash::Sha384).toHex();
        entered.fill(0);
        resetField();
        request("save",digest);
    }

    void request(const QString &op,const QByteArray &digest={})
    {
        if (socket) return;
        confirming = false;
        auto *client = socket = new QLocalSocket(this);
        client->setReadBufferSize(4096);
        if (op=="status") {
            state->setText("Checking…");
            status->clear();
        } else {
            status->setText(op=="save" ? "Saving…" : "Forgetting…");
        }
        updateActions();
        connect(client,&QLocalSocket::connected,this,[this,op,digest] {
            QJsonObject body{{"op",op}};
            if (op=="save") body.insert("digest",QString::fromLatin1(digest));
            const auto data = QJsonDocument(body).toJson(QJsonDocument::Compact)+'\n';
            if (socket->write(data)!=data.size()) finish({});
        });
        connect(client,&QLocalSocket::readyRead,this,[this] {
            if (socket->canReadLine()) finish(QJsonDocument::fromJson(socket->readLine()).object());
            else if (socket->bytesAvailable()>=socket->readBufferSize()) finish({});
        });
        connect(client,&QLocalSocket::disconnected,this,[this] {
            finish(QJsonDocument::fromJson(socket->readLine()).object());
        });
#if QT_VERSION >= QT_VERSION_CHECK(5,15,0)
        connect(client,&QLocalSocket::errorOccurred,this,
#else
        connect(client,static_cast<void (QLocalSocket::*)(QLocalSocket::LocalSocketError)>(
                    &QLocalSocket::error),this,
#endif
                [this](QLocalSocket::LocalSocketError error) {
            if (error!=QLocalSocket::PeerClosedError) finish({});
        });
        QTimer::singleShot(5000,client,[this,client] { if (socket==client) finish({}); });
        client->connectToServer(qEnvironmentVariable("K4_FT8_AUTH_SOCKET","/run/k4-ft8-test/auth.sock"));
    }

    void finish(const QJsonObject &reply)
    {
        if (!socket) return;
        disconnect(socket,nullptr,this,nullptr);
        socket->abort();
        socket->deleteLater();
        socket = nullptr;
        available = reply.value("ok").isBool() && reply.value("saved").isBool();
        saved = available && reply.value("saved").toBool();
        state->setText(!available ? "Unavailable" : saved ? "Saved" : "Not saved");
        state->setStyleSheet(saved ? "color:#78dfbc;font-weight:bold;" : "color:#ffd08d;");
        password->setPlaceholderText(saved ? "Enter a replacement password" : "Enter password");
        status->setText(available ? reply.value("text").toString()
                                  : "Password service unavailable. Tap Retry to check the saved login.");
        status->setStyleSheet(reply.value("ok").toBool() ? "" : "color:#ffb69a;");
        updateActions();
        if (available && isVisible()) password->setFocus(Qt::OtherFocusReason);
    }

    QLabel *state,*status;
    QLineEdit *password;
    QWidget *keyboard;
    std::array<QPushButton *,40> keys;
    QPushButton *clear,*save,*retry,*forget,*confirm,*keep,*caps,*symbols;
    QLocalSocket *socket = nullptr;
    bool available=false,saved=false,confirming=false;
};
