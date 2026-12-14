#pragma once

#include "practicesettings.h"
#include "ft8timing.h"
#include <QtCore/QDateTime>
#include <QtCore/QJsonObject>
#include <QtCore/QRegularExpression>
#include <QtCore/QStringList>

// The clock, station and decoded text are inputs. This model has no radio or
// audio interface. Its only outputs are the operator's preview and practice log.
class Ft8PracticeQso
{
public:
    enum class State { Preview, Queued, Transmitting, Listening, ChooseCaller, Manual, Complete, Halted };
    enum class Message { Cq, Grid, Report, RogerReport, Rrr, Rr73, Final73 };

    QString myCall, myGrid, partner, sentReport, receivedReport, nextMessage, status;
    QStringList history;
    int rxHz = 0, txHz = 1500, attempts = 0, maxAttempts = 6;
    bool even = true, autoSequence = true, callFirst = false, useRr73 = true;
    bool simulateReplies = true, ft4 = false;
    qint64 due = 0;
    State state = State::Preview;

    static QString report(int db) {
        db = qBound(-50, db, 49);
        return QString(db < 0 ? "-" : "+") + QString("%1").arg(qAbs(db), 2, 10, QChar('0'));
    }
    static QString sender(const QJsonObject &row) {
        QString name = row.value("station").toString();
        if (name.isEmpty()) name = row.value("call").toString();
        if (!name.isEmpty()) return Ft8PracticeSettings::validCall(name) ? name : QString();
        const auto words = row.value("message").toString().trimmed().toUpper().simplified().split(' ');
        if (words.size() < 2) return {};
        int index = 1;
        if ((words.first() == "CQ" || words.first() == "QRZ") && !Ft8PracticeSettings::validCall(words.at(1)) && words.size() >= 3) index = 2;
        name = words.at(index);
        if (name.startsWith('<') && name.endsWith('>')) name = name.mid(1, name.size() - 2);
        return Ft8PracticeSettings::validCall(name) ? name : QString();
    }

    void prepareReply(const QJsonObject &row, bool holdTx) {
        partner = sender(row);
        rxHz = row.value("hz").toInt();
        if (!holdTx) txHz = rxHz;
        if (row.value("snr").isDouble()) sentReport = report(row.value("snr").toInt());
        const qint64 decodedUtc = Ft8Timing::slotMs(row,ft4);
        validRow = decodedUtc > 0 && !partner.isEmpty() && partner != myCall;
        even = ((decodedUtc / Ft8Timing::period(ft4)) % 2) != 0;
        const QStringList parts = row.value("message").toString().simplified().toUpper().split(' ');
        Message first = Message::Grid;
        if (parts.size() == 3 && parts.first() == myCall && !sentReport.isEmpty()) {
            const QString last = parts.last();
            static const QRegularExpression signedReport("^[+-][0-9]{2}$");
            if (signedReport.match(last).hasMatch()) {
                receivedReport = last;
                first = Message::RogerReport;
            } else if (last != "RR73" && Ft8PracticeSettings::validGrid(last)) {
                first = Message::Report;
            }
        }
        setMessage(first);
    }
    void prepareCq() {
        validRow = true;
        setMessage(Message::Cq);
    }
    void begin(bool enabled, qint64 now) {
        if (!validRow) {
            status = "Choose another station with a decoded sender and UTC slot";
        } else if (!Ft8PracticeSettings::validCall(myCall) || !Ft8PracticeSettings::validGrid(myGrid)) {
            status = "Preview only · enter your callsign and grid in Station Setup";
        } else if (!enabled) {
            status = "Preview only · TX Enable is off";
        } else {
            queue(now);
        }
    }
    bool running() const {
        return state == State::Queued || state == State::Transmitting || state == State::Listening ||
               state == State::Manual || state == State::ChooseCaller;
    }
    bool replyPreview() const {
        return state == State::Preview && validRow && !partner.isEmpty() &&
               Ft8PracticeSettings::validCall(myCall) && Ft8PracticeSettings::validGrid(myGrid);
    }
    bool canPickNext() const {
        if (!running() || partner.isEmpty() || state == State::ChooseCaller) return false;
        // Once the final waveform has started there isn't another TX slot.
        return state != State::Transmitting || (message != Message::Rr73 && message != Message::Final73);
    }
    QString selectedTail() const {
        return pendingTail.isEmpty() ? nextMessage.section(' ',-1) : pendingTail;
    }
    bool pickNext(const QString &tail,qint64 now) {
        if (!canPickNext()) return false;
        if (!tail.isEmpty()) {
            if (tail == myGrid.left(4)) pending = Message::Grid;
            else if (!sentReport.isEmpty() && tail == sentReport) pending = Message::Report;
            else if (!sentReport.isEmpty() && tail == "R"+sentReport) pending = Message::RogerReport;
            else if (tail == "RRR") pending = Message::Rrr;
            else if (tail == "RR73") pending = Message::Rr73;
            else if (tail == "73") pending = Message::Final73;
            else return false;
        }
        pendingTail = tail;
        if (state == State::Manual && !tail.isEmpty()) queue(now);
        else if (state == State::Queued) updateQueuedText();
        return true;
    }
    void halt(const QString &why = QStringLiteral("Practice halted")) {
        if (!running()) return;
        // The last row is provisional until the simulated waveform finishes.
        if (state == State::Transmitting) history.removeLast();
        pendingTail.clear();
        state = State::Halted;
        status = why;
    }
    void useManualReply(qint64 now) {
        if (state == State::Manual) queue(now);
    }
    QStringList virtualCallers() const {
        QStringList calls = {"K1ABC", "W6XYZ", "N7QSO"};
        calls.removeAll(myCall);
        return calls.mid(0, 2);
    }
    void chooseCaller(const QString &call, qint64 now) {
        if (state != State::ChooseCaller || !virtualCallers().contains(call)) return;
        partner = call;
        rxHz = simulatedHz(call);
        if (!holdCqTx) txHz = rxHz;
        sentReport = report(-12);
        setMessage(Message::Report);
        advance(now);
    }
    void setHoldCqTx(bool value) { holdCqTx = value; }

    void tick(qint64 utc) {
        const int slotMs = Ft8Timing::period(ft4);
        if (state == State::Queued && utc >= audioStart) {
            if (utc >= due + Ft8Timing::audioEnd(ft4) ||
                (!joinedCurrentSlot && utc >= due + Ft8Timing::latestStart(ft4))) {
                log(utc, "Skipped late slot");
                queue(utc);
                return;
            }
            // Consume an edit only at the actual start. Until then Auto can
            // restore the sequencer's choice and a skipped slot keeps the edit.
            if (!pendingTail.isEmpty()) {
                pendingTail.clear();
                setMessage(pending);
            }
            state = State::Transmitting;
            status = "Simulated transmission";
            log(due, "Sim TX   " + nextMessage);
            return;
        }
        if (state == State::Transmitting && utc >= due + Ft8Timing::audioEnd(ft4)) {
            if (utc >= due + slotMs) {
                halt("Timing interrupted · practice halted");
                return;
            }
            ++attempts;
            if (message == Message::Final73 || message == Message::Rr73) {
                finish();
            } else {
                state = State::Listening;
                status = "Waiting for simulated reply";
            }
            return;
        }
        // Deliver the virtual partner near the end of its RX slot, just as an
        // early decode would arrive. This leaves time for the next full TX.
        if (state == State::Listening && utc >= due + 2*slotMs - 1500) {
            if (simulateReplies) answer(utc);
            else if (attempts >= maxAttempts && (pendingTail.isEmpty() || pending == message))
                halt("Attempt limit reached");
            else queue(utc);
        }
    }
    QString clockStatus(qint64 utc) const {
        if (!pendingTail.isEmpty() && state != State::Queued)
            return status + " · Next TX " + pendingTail;
        if (state == State::Queued)
            return QString(pendingTail.isEmpty() ? "Practice TX in %1 s   ·   %2 UTC"
                                                 : "One-time TX in %1 s   ·   %2 UTC")
                .arg(qMax<qint64>(0,(audioStart - utc + 999) / 1000))
                .arg(Ft8Timing::timeAt(due));
        return status;
    }

private:
    bool validRow = false, holdCqTx = true;
    bool joinedCurrentSlot = false;
    qint64 audioStart = 0;
    Message message = Message::Grid;
    Message pending = Message::Grid;
    QString pendingTail;
    void updateQueuedText() {
        if (pendingTail.isEmpty()) setMessage(message);
        else nextMessage = partner + " " + myCall + " " + pendingTail;
    }
    void setMessage(Message next) {
        if (message != next) attempts = 0;
        message = next;
        const QString call = myCall.isEmpty() ? "<MYCALL>" : myCall;
        const QString grid = myGrid.isEmpty() ? "<GRID>" : myGrid.left(4);
        const QString prefix = (partner.isEmpty() ? QString("<DXCALL>") : partner) + " " + call + " ";
        switch (next) {
        case Message::Cq: nextMessage = "CQ " + call + " " + grid; break;
        case Message::Grid: nextMessage = prefix + grid; break;
        case Message::Report: nextMessage = prefix + sentReport; break;
        case Message::RogerReport: nextMessage = prefix + "R" + sentReport; break;
        case Message::Rrr: nextMessage = prefix + "RRR"; break;
        case Message::Rr73: nextMessage = prefix + "RR73"; break;
        case Message::Final73: nextMessage = prefix + "73"; break;
        }
    }
    void log(qint64 utc, const QString &line) {
        history << Ft8Timing::timeAt(utc) + "   " + line;
        while (history.size() > 32) history.removeFirst();
    }
    void queue(qint64 now) {
        updateQueuedText();
        due = Ft8Timing::nextSlot(now, even, ft4);
        joinedCurrentSlot = now >= due;
        audioStart = qMax(now,due) + Ft8Timing::audioOffset(ft4);
        state = State::Queued;
        status = "Queued";
    }
    void advance(qint64 now) {
        if (autoSequence || !pendingTail.isEmpty()) queue(now);
        else {
            state = State::Manual;
            status = "Manual sequence · review the next message";
        }
    }
    void finish() {
        pendingTail.clear();
        state = State::Complete;
        status = "Practice contact complete";
    }
    int simulatedHz(const QString &call) const {
        return call == virtualCallers().first() ? 1240 : 1720;
    }
    void answer(qint64 utc) {
        const qint64 rxSlot = due + Ft8Timing::period(ft4);
        if (message == Message::Cq) {
            const auto calls = virtualCallers();
            for (const auto &call : calls) log(rxSlot, "Sim RX   " + myCall + " " + call + " FN42");
            state = State::ChooseCaller;
            status = "Choose a simulated caller";
            if (callFirst) chooseCaller(calls.first(), utc);
            return;
        }
        const QString prefix = "Sim RX   " + myCall + " " + partner + " ";
        switch (message) {
        case Message::Grid:
            receivedReport = "-09";
            if (sentReport.isEmpty()) sentReport = "-12"; // Virtual partner's measured SNR
            log(rxSlot, prefix + receivedReport);
            setMessage(Message::RogerReport);
            break;
        case Message::RogerReport:
            log(rxSlot, prefix + "RR73");
            setMessage(Message::Final73);
            break;
        case Message::Report:
            receivedReport = "-09";
            log(rxSlot, prefix + "R" + receivedReport);
            setMessage(useRr73 ? Message::Rr73 : Message::Rrr);
            break;
        case Message::Rrr:
            log(rxSlot, prefix + "73");
            finish();
            return;
        default: return;
        }
        advance(utc);
    }
};
