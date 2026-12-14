#pragma once

#include <QtCore/QDateTime>
#include <QtCore/QJsonObject>
#include <limits>

namespace Ft8Timing
{
constexpr int periodMs = 15000;
constexpr int latestStartMs = periodMs * 3 / 4;
constexpr int audioOffsetMs = 500;
constexpr int waveformMs = 12640;

constexpr int period(bool ft4) { return ft4 ? 7500 : periodMs; }
constexpr int audioOffset(bool ft4) { return ft4 ? 300 : audioOffsetMs; }
constexpr int waveform(bool ft4) { return ft4 ? 5040 : waveformMs; }
constexpr int audioEnd(bool ft4) { return audioOffset(ft4)+waveform(ft4); }
// QK4 Mobile also requires 600 ms remaining before the end of the waveform.
constexpr int latestStart(bool ft4) { return ft4 ? audioEnd(true)-600 : latestStartMs; }
inline QString mode(bool ft4) { return ft4 ? QStringLiteral("FT4") : QStringLiteral("FT8"); }

// IPC timestamps are seconds, including the half second on odd FT4 periods.
// Reject off-grid timestamps instead of silently rounding them to another slot.
inline qint64 slotMs(double seconds,bool ft4)
{
    const double scaled=seconds*1000.0;
    if (!(scaled>0 && scaled < double(std::numeric_limits<qint64>::max()))) return 0;
    const qint64 ms=qint64(scaled);
    return ms%period(ft4)==0 && ms/1000.0==seconds ? ms : 0;
}
inline qint64 slotMs(const QJsonObject &row,bool ft4)
{
    if (row.contains("mode") && row.value("mode").toString()!=mode(ft4)) return 0;
    return slotMs(row.value("utc").toDouble(),ft4);
}
inline QString timeAt(qint64 ms)
{
    const auto time=QDateTime::fromMSecsSinceEpoch(ms,Qt::UTC);
    return time.toString("HH:mm:ss")+(ms%1000==500 ? QStringLiteral(".5") : QString());
}

// QK4 Mobile can join a matching period already in progress. The sender
// skips the elapsed waveform samples and still finishes at the normal UTC time.
inline qint64 nextSlot(qint64 now, bool even, bool ft4=false)
{
    const auto length=period(ft4);
    qint64 slot = now / length;
    if (now % length >= latestStart(ft4)) ++slot;
    if ((slot % 2 == 0) != even) ++slot;
    return slot * length;
}
}
