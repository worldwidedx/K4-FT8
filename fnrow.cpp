#include <QtCore/QDir>
#include <QtCore/QFile>
#include <QtCore/QJsonArray>
#include <QtCore/QJsonObject>
#include <QtCore/QPluginLoader>
#include <QtCore/QRegularExpression>
#include <QtCore/QSet>
#include <QtGui/QGenericPlugin>
#ifdef Q_OS_LINUX
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#endif
#include "fnrow.h"

namespace {
#ifdef Q_OS_LINUX
bool trusted(const QString &path, bool directory)
{
    struct statx info {};
    if (statx(AT_FDCWD, QFile::encodeName(path).constData(), AT_SYMLINK_NOFOLLOW,
              STATX_BASIC_STATS, &info) != 0) return false;
#ifdef K4_FN_OFFSCREEN_FIXTURE
    const uid_t owner = geteuid();
#else
    const uid_t owner = 0;
#endif
    return info.stx_uid == owner && !(info.stx_mode & (S_IWGRP | S_IWOTH)) &&
        (directory ? S_ISDIR(info.stx_mode) : S_ISREG(info.stx_mode) && info.stx_nlink == 1);
}
#endif

QVector<K4FnApp *> registeredApps(QObject *owner)
{
    QVector<K4FnApp *> result;
#ifdef Q_OS_LINUX
#ifdef K4_FN_OFFSCREEN_FIXTURE
    if (QGuiApplication::platformName() != QStringLiteral("offscreen")) return result;
    const QString prefix = QDir::homePath();
#else
    const QString prefix;
#endif
    const QString opt = prefix + QStringLiteral("/opt");
    const QString host = opt + QStringLiteral("/k4-fn-row");
    const QString entries = host + QStringLiteral("/apps.d");
    if (!trusted(opt, true) || !trusted(host, true) || !trusted(entries, true)) return result;
    const QRegularExpression entryName(QStringLiteral(R"(\A[0-9]{2}-[a-z0-9][a-z0-9-]{0,47}\.app\z)"));
    const QRegularExpression entryLine(QStringLiteral(
        R"(\A/opt/(k4-[a-z0-9][a-z0-9-]{0,47})/plugins/generic/lib(k4[a-z0-9_]{1,47})\.so \2\n\z)"));
    QSet<QString> seen;
    for (const auto &name : QDir(entries).entryList(QDir::Files | QDir::NoSymLinks, QDir::Name)) {
        if (result.size() == 7) break;
        const QString file = entries + '/' + name;
        if (!entryName.match(name).hasMatch() || !trusted(file, false)) continue;
        QFile registration(file);
        if (!registration.open(QIODevice::ReadOnly) || registration.size() > 256) continue;
        const auto match = entryLine.match(QString::fromLatin1(registration.read(257)));
        if (!match.hasMatch()) continue;
        const QString key = match.captured(2);
        if (key == QStringLiteral("k4fnrow") || seen.contains(key)) continue;
        const QString app = opt + '/' + match.captured(1);
        const QString plugins = app + QStringLiteral("/plugins");
        const QString generic = plugins + QStringLiteral("/generic");
        const QString library = generic + QStringLiteral("/lib") + key + QStringLiteral(".so");
        if (app == host || !trusted(app, true) || !trusted(plugins, true) ||
            !trusted(generic, true) || !trusted(library, false)) continue;

        // Check the Qt metadata before executing any app plugin code.
        auto *loader = new QPluginLoader(library, owner);
        const auto metadata = loader->metaData();
        const auto appInfo = metadata.value("MetaData").toObject();
        if (metadata.value("IID").toString() == QLatin1String(QGenericPluginFactoryInterface_iid) &&
            appInfo.value("K4FnApp").toInt() == 1 && appInfo.value("Keys").toArray().contains(key)) {
            auto *plugin = qobject_cast<QGenericPlugin *>(loader->instance());
            if (auto *action = qobject_cast<K4FnApp *>(plugin)) {
                result.append(action);
                seen.insert(key);
                continue;
            }
        }
        delete loader;
    }
#else
    Q_UNUSED(owner);
#endif
    return result;
}
} // namespace

class FnRowPlugin final : public QGenericPlugin
{
    Q_OBJECT
    Q_PLUGIN_METADATA(IID QGenericPluginFactoryInterface_iid FILE "fnrowplugin.json")
public:
    QObject *create(const QString &key, const QString &) override
    {
        if (key.compare(QStringLiteral("k4fnrow"), Qt::CaseInsensitive) != 0) return nullptr;
        return new FnObserver(registeredApps(this));
    }
};

#include "fnrow.moc"
