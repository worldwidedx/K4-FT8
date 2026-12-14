#pragma once

#include <QtCore/QDateTime>
#include <QtCore/QDir>
#include <QtCore/QFile>
#include <QtCore/QFileInfo>
#include <QtCore/QJsonDocument>
#include <QtCore/QJsonObject>
#include <QtCore/QLockFile>
#include <QtCore/QRegularExpression>
#include <QtCore/QSaveFile>

struct Ft8PracticeSettings
{
    QString call, grid;
    bool holdTx = true, autoSequence = true, callFirst = false, useRr73 = true, cqEven = true;
    int maxAttempts = 6;
    QJsonObject practiceCalibrations;

    static QString settingsPath()
    {
        const auto overridePath = qEnvironmentVariable("K4_FT8_PRACTICE_SETTINGS");
        if (!overridePath.isEmpty() && QFileInfo(overridePath).isAbsolute()) return overridePath;
        return QStringLiteral("/run/k4-ft8-test/practice-settings.json");
    }

    static bool validCall(const QString &value)
    {
        static const QRegularExpression rule("^(?=.{3,11}$)(?=.*[A-Z])(?=.*[0-9])[A-Z0-9]+(?:/[A-Z0-9]+)?$");
        return rule.match(value).hasMatch();
    }

    static bool validGrid(const QString &value)
    {
        static const QRegularExpression rule("^[A-R]{2}[0-9]{2}([A-X]{2})?$");
        return rule.match(value).hasMatch();
    }

    bool hasIdentity() const { return validCall(call) && validGrid(grid); }

    bool calibrated(const QString &band) const
    {
        const auto record = practiceCalibrations.value(band).toObject();
        const auto drive = record.value("driveDb").toDouble(1);
        return record.value("model").toInt() == 1 && record.value("kind").toString() == "simulated"
            && drive >= -90.3 && drive <= -6 && QDateTime::fromString(record.value("utc").toString(), Qt::ISODate).isValid();
    }

    static QString bandForHz(qint64 hz)
    {
        struct Range { int low, high; const char *name; };
        // Same receive-band boundaries as QK4 Mobile's FT8 selector.
        static const Range ranges[] = {
            {1800000,2000000,"160m"}, {3500000,4000000,"80m"}, {5250000,5450000,"60m"},
            {7000000,7300000,"40m"}, {10100000,10150000,"30m"}, {14000000,14350000,"20m"},
            {18068000,18168000,"17m"}, {21000000,21450000,"15m"}, {24890000,24990000,"12m"},
            {28000000,29700000,"10m"}, {50000000,54000000,"6m"}
        };
        for (const auto &r : ranges) if (hz >= r.low && hz <= r.high) return QLatin1String(r.name);
        return {};
    }

    static Ft8PracticeSettings load(QString *error = nullptr)
    {
        QJsonObject doc;
        QString problem;
        if (!read(doc, problem)) {
            if (error) *error = problem;
            return {};
        }
        const auto station = doc.value("station").toObject();
        const auto seq = doc.value("sequencing").toObject();
        Ft8PracticeSettings s;
        s.call = station.value("call").toString();
        s.grid = station.value("grid").toString();
        s.holdTx = seq.value("holdTx").toBool(s.holdTx);
        s.autoSequence = seq.value("autoSequence").toBool(s.autoSequence);
        s.callFirst = seq.value("callFirst").toBool(s.callFirst);
        s.useRr73 = seq.value("useRr73").toBool(s.useRr73);
        s.cqEven = seq.value("cqEven").toBool(s.cqEven);
        s.maxAttempts = qBound(1, seq.value("maxAttempts").toInt(s.maxAttempts), 20);
        s.practiceCalibrations = doc.value("practiceCalibrations").toObject();
        if (error) error->clear();
        return s;
    }

    // Reload under a process lock. Each editor submits only changed fields so
    // an LCD edit and an HDMI edit to different fields are both preserved.
    static bool merge(const QString &section, const QJsonObject &changes, QString &error)
    {
        const auto path = settingsPath();
        if (!QDir().mkpath(QFileInfo(path).absolutePath())) {
            error = "Cannot create the practice settings folder.";
            return false;
        }
        QLockFile lock(path + ".lock");
        if (!lock.tryLock(250)) {
            error = "Settings are busy. Try Save again.";
            return false;
        }
        if (QFileInfo::exists(QFileInfo(path).absolutePath()+"/uninstall.pending")) {
            error = "FT8/FT4 removal is in progress.";
            return false;
        }
        QJsonObject doc;
        if (!read(doc, error)) return false;
        auto group = doc.value(section).toObject();
        for (auto it = changes.begin(); it != changes.end(); ++it) group.insert(it.key(), it.value());
        doc.insert(section, group);
        doc.insert("schemaVersion", 1);
        QSaveFile file(path);
        const auto data = QJsonDocument(doc).toJson(QJsonDocument::Compact);
        // The installed UI owns this directory. Its setgid bit gives only
        // the limited FT8/FT4 service group read access to the saved settings.
        if (!file.open(QIODevice::WriteOnly) ||
                (path==QStringLiteral("/var/local/k4-ft8-panel/practice-settings.json") &&
                 !file.setPermissions(QFile::ReadOwner|QFile::WriteOwner|QFile::ReadGroup)) ||
                file.write(data) != data.size() || !file.commit()) {
            error = "Could not save settings: " + file.errorString();
            return false;
        }
        return true;
    }

private:
    static bool read(QJsonObject &doc, QString &error)
    {
        QFile file(settingsPath());
        if (!file.exists()) return true;
        if (!file.open(QIODevice::ReadOnly)) {
            error = "Could not read settings: " + file.errorString();
            return false;
        }
        const auto json = QJsonDocument::fromJson(file.readAll());
        if (!json.isObject() || json.object().value("schemaVersion").toInt() != 1) {
            error = "Practice settings file is invalid.";
            return false;
        }
        doc = json.object();
        return true;
    }
};
