#pragma once

#include <QtCore/QJsonDocument>
#include <QtCore/QJsonObject>
#include <QtCore/QTimer>
#include <QtNetwork/QLocalSocket>
#include <functional>
#include <utility>

// One newline-delimited request per connection. Destroying the caller also
// cancels its callback. A timed-out mutation is never automatically replayed.
class Ft8LogbookClient final : public QLocalSocket
{
public:
    using Reply = std::function<void(const QJsonObject &)>;

    static void request(QObject *context, const QJsonObject &body, Reply done)
    {
        auto *client = new Ft8LogbookClient(context, std::move(done));
        QTimer::singleShot(0, client, [client,body] { client->start(body); });
    }

private:
    Ft8LogbookClient(QObject *context, Reply done)
        : QLocalSocket(context), callback(std::move(done)) {}

    void start(const QJsonObject &body)
    {
        setReadBufferSize(65536);
        connect(this, &QLocalSocket::connected, this, [this,body] {
            const auto data = QJsonDocument(body).toJson(QJsonDocument::Compact) + '\n';
            if (write(data)!=data.size()) fail("Could not send the logbook request.");
        });
        connect(this, &QLocalSocket::readyRead, this, [this] { readReply(); });
        connect(this, &QLocalSocket::disconnected, this, [this] {
            if (canReadLine()) readReply();
            else fail("Logbook disconnected before confirming the request.");
        });
#if QT_VERSION >= QT_VERSION_CHECK(5,15,0)
        connect(this, &QLocalSocket::errorOccurred, this,
#else
        connect(this, static_cast<void (QLocalSocket::*)(QLocalSocket::LocalSocketError)>(
                    &QLocalSocket::error), this,
#endif
                [this](QLocalSocket::LocalSocketError error) {
            if (error!=QLocalSocket::PeerClosedError) fail("Logbook service unavailable.");
        });
        const bool exporting = body.value("op").toString()=="export";
        const bool stationData = body.value("op").toString().startsWith("station_");
        QTimer::singleShot(exporting ? 60000 : stationData ? 35000 : 8000, this, [this,exporting] {
            fail(exporting ? "USB export timed out. Check the drive before retrying."
                           : "No response from the logbook. Check the log before retrying.");
        });
        connectToServer(qEnvironmentVariable("K4_FT8_LOG_SOCKET", "/run/k4-ft8-test/log.sock"));
    }

    void readReply()
    {
        if (!canReadLine()) {
            if (bytesAvailable()>=readBufferSize()) fail("Logbook response too large.");
            return;
        }
        const auto reply = QJsonDocument::fromJson(readLine()).object();
        if (!reply.value("ok").isBool()) fail("Invalid logbook response.");
        else finish(reply);
    }

    void fail(const QString &text) { finish({{"ok",false},{"text",text}}); }

    void finish(const QJsonObject &reply)
    {
        if (!callback) return;
        Reply done;
        done.swap(callback);
        disconnect(this, nullptr, this, nullptr);
        abort();
        deleteLater();
        done(reply);
    }

    Reply callback;
};
