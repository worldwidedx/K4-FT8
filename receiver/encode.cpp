// SPDX-License-Identifier: GPL-3.0-or-later
// Convert an exact, standard FT8 or FT4 message to the PCM used by QK4 Mobile.
#include "ft8transmitter.h"
#include <QByteArray>
#include <cstdio>

int main(int argc, char **argv)
{
    const bool ft4 = argc == 4 && QByteArray(argv[3]) == "FT4";
    if (argc != 3 && !ft4) {
        std::fputs("Usage: k4-ft8-encode AUDIO_HZ 'MESSAGE' [FT4] > mono_12000_s16le\n", stderr);
        return 2;
    }
    const QByteArray hzText(argv[1]);
    bool valid = false;
    const int hz = hzText.toInt(&valid);
    const QByteArray text(argv[2]);
    const QString message = QString::fromLatin1(text);
    if (!valid || hzText != QByteArray::number(hz) || text.isEmpty() || text.size() > 35 ||
        message != message.simplified().toUpper() || text.contains('\n') || text.contains('\r')) {
        std::fputs("Expected integer audio Hz and one uppercase FT8 or FT4 message.\n", stderr);
        return 2;
    }
    QString error;
    const auto samples = ft8TransmitWaveform(message, ft4 ? Ft8::Mode::FT4 : Ft8::Mode::FT8, hz, &error);
    if (samples.isEmpty()) {
        std::fprintf(stderr, "%s\n", qPrintable(error));
        return 2;
    }
    static_assert(Q_BYTE_ORDER == Q_LITTLE_ENDIAN, "K4 PCM output is little-endian");
    if (samples.size() != (ft4 ? 60480 : 151680) ||
        std::fwrite(samples.constData(), sizeof(qint16), size_t(samples.size()), stdout) != size_t(samples.size()))
        return 1;
    return std::fflush(stdout) == 0 ? 0 : 1;
}
