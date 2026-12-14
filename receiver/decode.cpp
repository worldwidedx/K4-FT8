// SPDX-License-Identifier: GPL-3.0-or-later
// One UTC slot of K4 Main RX PCM -> decoded messages. No radio I/O.
#include "ft8snr.h"
#include <QByteArray>
#include <QHash>
#include <QJsonDocument>
#include <QJsonObject>
#include <QSet>
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdio>
#include <cstring>
extern "C" {
#include <common/monitor.h>
#include <ft8/message.h>
}

namespace {
constexpr int sampleRate = 12000;
QHash<quint32, QByteArray> &knownCalls() {
    static QHash<quint32, QByteArray> calls;
    return calls;
}

bool lookupCall(ftx_callsign_hash_type_t type, uint32_t value, char *out) {
    const int shift = type == FTX_CALLSIGN_HASH_10_BITS ? 12 :
                      type == FTX_CALLSIGN_HASH_12_BITS ? 10 : 0;
    QByteArray match;
    const auto &calls = knownCalls();
    for (auto it = calls.constBegin(); it != calls.constEnd(); ++it) {
        if ((it.key() >> shift) != value) continue;
        if (!match.isEmpty() && match != it.value()) return false;
        match = it.value();
    }
    if (match.isEmpty()) return false;
    std::memcpy(out, match.constData(), size_t(match.size() + 1));
    return true;
}

void saveCall(const char *call, uint32_t hash) {
    knownCalls().insert(hash, QByteArray(call).left(11));
}

QByteArray sender(const QByteArray &message, const ftx_message_offsets_t &fields) {
    if (fields.types[1] != FTX_FIELD_CALL || fields.offsets[1] < 0) return {};
    const auto call = message.mid(fields.offsets[1]).split(' ').first();
    if (call.isEmpty() || call == "<...>") return {};
    if (call.startsWith('<') && call.endsWith('>')) return call.mid(1, call.size() - 2);
    return call;
}

int decode(const QVector<float> &audio, double utc, Ft8::Mode mode) {
    const bool ft4 = mode == Ft8::Mode::FT4;
    monitor_t monitor{};
    const monitor_config_t config{100, 3300, sampleRate, 2, 2, ft4 ? FTX_PROTOCOL_FT4 : FTX_PROTOCOL_FT8};
    monitor_init(&monitor, &config);
    for (int start = 0; start + monitor.block_size <= audio.size(); start += monitor.block_size)
        monitor_process(&monitor, audio.constData() + start);

    std::array<ftx_candidate_t, 140> candidates{};
    const int count = ftx_find_candidates(&monitor.wf, int(candidates.size()), candidates.data(), 10);
    std::sort(candidates.begin(), candidates.begin() + count,
              [](const auto &a, const auto &b) { return a.score > b.score; });
    ftx_callsign_hash_interface_t hashes{lookupCall, saveCall};
    QSet<QByteArray> seen;
    std::unique_ptr<Ft8Snr> meter;
    for (int i = 0; i < count; ++i) {
        const auto &cand = candidates[i];
        ftx_message_t msg{};
        ftx_decode_status_t status{};
        if (!ftx_decode_candidate(&monitor.wf, &cand, 25, &msg, &status)) continue;
        char text[FTX_MAX_MESSAGE_LENGTH]{};
        ftx_message_offsets_t fields{};
        if (ftx_message_decode(&msg, &hashes, text, &fields) != FTX_MESSAGE_RC_OK) continue;
        const QByteArray message(text);
        if (message.isEmpty() || seen.contains(message)) continue;
        seen.insert(message);
        const double hz = (monitor.min_bin + cand.freq_offset + double(cand.freq_sub) / monitor.wf.freq_osr)
                          / monitor.symbol_period;
        const double start = (cand.time_offset + double(cand.time_sub) / monitor.wf.time_osr - 1)
                             * monitor.symbol_period;
        if (!meter) meter = std::make_unique<Ft8Snr>(audio, mode);
        const auto snr = meter->estimate(msg.payload, hz, start);
        QJsonObject row{
            {"type", "decode"}, {"mode", Ft8::modeName(mode)}, {"utc", utc}, {"hz", qRound(hz)},
            {"dt", start - (ft4 ? 0.3 : 0.5)}, {"score", cand.score},
            {"snr", snr ? QJsonValue(*snr) : QJsonValue(QJsonValue::Null)},
            {"station", QString::fromLatin1(sender(message, fields))},
            {"message", QString::fromLatin1(message)}};
        const auto line = QJsonDocument(row).toJson(QJsonDocument::Compact);
        if (std::puts(line.constData()) < 0) {
            monitor_free(&monitor);
            return 1;
        }
    }
    monitor_free(&monitor);
    return std::fflush(stdout) == 0 ? 0 : 1;
}
}

int main(int argc, char **argv) {
    const bool ft4 = argc == 3 && QByteArray(argv[2]) == "FT4";
    const auto mode = ft4 ? Ft8::Mode::FT4 : Ft8::Mode::FT8;
    const int periodMs = Ft8::periodMs(mode);
    const int slotLength = periodMs * sampleRate / 1000;
    // Integer and half-second UTC times are exactly representable. Parse
    // the decimal suffix separately so no off-slot time can round onto one.
    QByteArray seconds = argc == 2 || ft4 ? QByteArray(argv[1]) : QByteArray();
    const bool half = ft4 && seconds.endsWith(".5");
    if (ft4 && (half || seconds.endsWith(".0"))) seconds.chop(2);
    bool valid = false;
    const qint64 whole = seconds.toLongLong(&valid);
    if (!valid || whole < 0 || whole > 253402300799LL ||
        (whole * 1000 + (half ? 500 : 0)) % periodMs != 0) {
        std::fputs("Usage: k4-ft8-decode UTC_SLOT_SECONDS [FT4] < mono_12000_s16le\n", stderr);
        return 2;
    }
    // This worker targets little-endian K4 Linux and receives exactly one slot.
    std::array<int16_t, 4096> pcm;
    QVector<float> audio(slotLength);
    for (int pos = 0; pos < slotLength;) {
        const size_t want = std::min(pcm.size(), size_t(slotLength - pos));
        if (std::fread(pcm.data(), sizeof(pcm[0]), want, stdin) != want) {
            std::fputs("Receive slot ended early\n", stderr);
            return 2;
        }
        for (size_t i = 0; i < want; ++i) audio[pos++] = pcm[i] / 32768.0f;
    }
    if (std::fgetc(stdin) != EOF || std::ferror(stdin)) {
        std::fputs("Receive slot length mismatch\n", stderr);
        return 2;
    }
    return decode(audio, whole + (half ? 0.5 : 0.0), mode);
}
