#pragma once

#include "practiceqso.h"
#include "nexttx.h"
#include <QtCore/QScopedValueRollback>
#include <QtCore/QTimer>
#include <QtGui/QCloseEvent>
#include <QtGui/QHideEvent>
#include <QtGui/QShowEvent>
#include <QtWidgets/QComboBox>
#include <QtWidgets/QLabel>
#include <QtWidgets/QPlainTextEdit>
#include <QtWidgets/QPushButton>
#include <QtWidgets/QVBoxLayout>
#include <QtWidgets/QWidget>
#include <functional>

// The transport owns PTT, the slot clock and calibration. Only a confirmed
// 'sent' lets the exchange accept the other station's next over.
class LiveExchange final : public QWidget
{
public:
    explicit LiveExchange(QWidget *parent,
                          std::function<qint64()> utcMilliseconds=QDateTime::currentMSecsSinceEpoch)
        : QWidget(parent), utcMilliseconds(utcMilliseconds)
    {
        setObjectName("k4Ft8LiveExchange");
        setAttribute(Qt::WA_StyledBackground);
        setSizePolicy(QSizePolicy::Ignored,QSizePolicy::Expanding);
        setStyleSheet("#k4Ft8LiveExchange {background:#101b26;border:1px solid #435666;}"
            "#k4Ft8LiveExchange QLabel {color:#d9e6ee;font:15px sans-serif;background:transparent;}"
            "#k4Ft8LiveExchange #k4LiveExchangeTitle {color:#fff;font:bold 18px sans-serif;}"
            "#k4Ft8LiveExchange #k4LiveExchangeMessage {color:#fff;font:bold 21px sans-serif;}"
            "#k4Ft8LiveExchange #k4LiveExchangeStatus {color:#ffbc85;font:16px sans-serif;}"
            "#k4Ft8LiveExchange QPushButton,#k4Ft8LiveExchange QComboBox {background:#284152;color:white;"
            "font:bold 15px sans-serif;padding:2px 8px;border:1px solid #768c9e;border-radius:4px;}"
            "#k4Ft8LiveExchange QPushButton#k4LiveExchangeHalt {background:#623329;border-color:#b37860;}"
            "#k4Ft8LiveExchange QPushButton:disabled {background:#1c2933;color:#82919b;border-color:#40505b;}"
            "#k4Ft8LiveExchange QPlainTextEdit {background:#0b151e;color:#c9dbe6;"
            "border:1px solid #314352;font:19px monospace;}");
        auto *layout=new QVBoxLayout(this);
        layout->setContentsMargins(9,6,9,6);
        layout->setSpacing(3);
        auto *header=new QHBoxLayout;
        heading=new QLabel(this);
        heading->setObjectName("k4LiveExchangeTitle");
        heading->setTextFormat(Qt::PlainText);
        heading->setWordWrap(true);
        header->addWidget(heading,1);
        auto *back=new QPushButton("Hide",this);
        back->setObjectName("k4LiveExchangeBack");
        back->setMinimumSize(52,34);
        back->setToolTip("Expand the receive list and keep the exchange running");
        header->addWidget(back);
        layout->addLayout(header);
        target=new QLabel(this);
        target->setObjectName("k4LiveExchangeTarget");
        message=new QLabel(this);
        status=new QLabel(this);
        message->setObjectName("k4LiveExchangeMessage");
        status->setObjectName("k4LiveExchangeStatus");
        for (auto *l : {target,message,status}) {
            l->setTextFormat(Qt::PlainText);
            l->setWordWrap(true);
            layout->addWidget(l);
        }
        history=new QPlainTextEdit(this);
        history->setReadOnly(true);
        history->document()->setDocumentMargin(2);
        history->setFocusPolicy(Qt::NoFocus);
        history->setSizePolicy(QSizePolicy::Ignored,QSizePolicy::Ignored);
        history->setMinimumHeight(25);
        history->setObjectName("k4LiveExchangeHistory");
        layout->addWidget(history,1);
        picker=new NextTxPicker(this,"k4Live");
        layout->addWidget(picker,1);
        auto *controls=new QHBoxLayout;
        controls->setSpacing(5);
        picker->addControls(controls);
        callers=new QComboBox(this);
        callers->setMinimumContentsLength(5);
        callers->setSizeAdjustPolicy(QComboBox::AdjustToMinimumContentsLengthWithIcon);
        callers->setMinimumHeight(36);
        controls->addWidget(callers);
        advance=new QPushButton("Queue next",this);
        advance->setObjectName("k4LiveExchangeAdvance");
        advance->setMinimumHeight(36);
        controls->addWidget(advance);
        controls->addStretch();
        haltKey=new QPushButton("Halt",this);
        haltKey->setObjectName("k4LiveExchangeHalt");
        haltKey->setMinimumSize(60,36);
        haltKey->setToolTip("Stop this exchange and keep TX enabled");
        controls->addWidget(haltKey);
        layout->addLayout(controls);
        timer.setTimerType(Qt::PreciseTimer);
        timer.setInterval(100);
        connect(&timer,&QTimer::timeout,this,[this] { tick(); });
        picker->onOpen=[this](bool open) {
            history->setVisible(!open);
            advance->setVisible(!open && (choosing || phase==Manual));
            if (!open) history->moveCursor(QTextCursor::End);
            showStatus();
        };
        picker->onPick=[this](const QString &tail) { pickNext(tail); };
        connect(back,&QPushButton::clicked,this,[this] {
            QScopedValueRollback<bool> navigation(returningToList,true);
            hide();
        });
        connect(haltKey,&QPushButton::clicked,this,[this] {
            haltContact("Exchange halted");
            close();
        });
        connect(advance,&QPushButton::clicked,this,[this] {
            if (choosing) {
                const auto row=callers->currentData().toJsonObject();
                if (row.isEmpty()) return;
                acceptCaller(row);
            }
            if (phase==Manual && armed) queue();
        });
        hide();
    }

    std::function<void(const QJsonObject &)> send;
    std::function<void(const QJsonObject &)> completed;
    std::function<void(const QString &)> disarm;
    std::function<void(const QString &)> haltExchange;
    std::function<void()> onSequenceChanged;
    std::function<void(bool)> onPanelVisible;
    bool engaged() const { return armed; }
    void setFt4(bool value)
    {
        if (armed || ft4==value) return;
        awaiting73=false;
        ft4=value;
        // Leave room for ".5" beside two six-character calls in the split
        // pane without reducing the operator's 19 px history font.
        auto font=history->font();
        font.setLetterSpacing(QFont::AbsoluteSpacing,ft4 ? -0.5 : 0);
        history->setFont(font);
        previewRequested=false;
        previewRow={};
    }
    bool hasReplyPreview() const { return isVisible() && !armed && !previewRow.isEmpty(); }
    // Only the operator's TX Enable click can request a preview start. A later
    // re-arm, opening another station or hiding the preview invalidates it.
    void requestPreview(bool requested) { previewRequested=requested && hasReplyPreview(); }
    void startRequestedPreview(const Ft8PracticeSettings &settings)
    {
        if (!previewRequested || !hasReplyPreview()) return;
        previewRequested=false;
        const auto row=previewRow;
        if (!canReplyTo(row,settings) || settings.call!=options.call || settings.grid!=options.grid) {
            backendStopped("Preview expired · hold a fresh decode");
            return;
        }
        options=settings;
        previewRow={};
        armed=true;
        haltKey->setEnabled(true);
        timer.start();
        queue();
        if (onSequenceChanged) onSequenceChanged();
    }
    int transmitHz() const { return txHz; }
    void setTransmitHz(int hz)
    {
        txHz=qBound(100,hz,3200);
        updateTarget();
        // The current slot is already queued (or being sent). In the
        // listening and manual phases queue() will use the new offset.
        if (armed && phase==Busy && send)
            send({{"op","tx_offset"},{"mode",Ft8Timing::mode(ft4)},{"hz",txHz},{"utc",pendingUtc/1000.0}});
    }
    bool matchesOffset(const QJsonObject &event) const
    {
        return armed && phase==Busy && event.value("hz").toInt()==txHz &&
               Ft8Timing::slotMs(event,ft4)==pendingUtc;
    }
    QString contact() const { return partner; }
    bool replacingPending() const { return armed && replacing; }
    void pendingCanceled()
    {
        // The controller has retired the unsent request and confirmed RX.
        // Submit a fresh exchange ID without losing contact history or parity.
        if (!replacingPending()) return;
        replacing=false;
        phase=Listening;
        stage=originalStage;
        message->setText(originalMessage);
        attempts=originalAttempts;
        queue();
    }
    bool canReplyTo(const QJsonObject &row,const Ft8PracticeSettings &settings) const
    {
        const QString sender=Ft8PracticeQso::sender(row);
        const qint64 utc=Ft8Timing::slotMs(row,ft4);
        const qint64 age=utcMilliseconds()-utc;
        return settings.hasIdentity() && !sender.isEmpty() && sender!=settings.call &&
               utc>0 && age>=0 && age<=90000;
    }

    void switchingTo(const QString &call)
    {
        backendStopped("Stopping previous exchange · switching to "+call);
        haltKey->setEnabled(true);
        show();
    }

    void openExchange(const QJsonObject &row, bool callingCq, int selectedHz,
                      const Ft8PracticeSettings &settings, bool enabled)
    {
        awaiting73=false;
        clearChoices();
        phase=Idle; options=settings; txHz=selectedHz;
        partner.clear(); sentReport.clear(); attempts=0; lastTx=0; afterTx=0; lastRx=0; pendingUtc=0;
        startedUtc=0; confirmedHz=0; partnerGrid.clear(); receivedReport.clear(); confirmedReport.clear();
        waitingReplies.clear(); completedRxSlot=0;
        finishTxRow(false);
        callers->clear(); choosing=false; history->clear(); advance->hide(); callers->hide();
        haltKey->setEnabled(enabled);
        bool valid=settings.hasIdentity();
        if (callingCq) {
            even=options.cqEven; rxHz=0;
            setMessage(Cq,"CQ "+options.call+" "+options.grid.left(4));
        } else {
            partner=Ft8PracticeQso::sender(row);
            const qint64 utc=Ft8Timing::slotMs(row,ft4);
            const auto words=row.value("message").toString().simplified().split(' ');
            even=(utc/Ft8Timing::period(ft4))%2;
            rxHz=row.value("hz").toInt();
            if (!options.holdTx) txHz=rxHz;
            valid=canReplyTo(row,settings);
            rememberReport(row);
            if (words.size()>=3 && words.at(words.size()-2)==partner) rememberGrid(words.last());
            setMessage(Grid,prefix()+options.grid.left(4));
            if (words.size()==3 && words.at(0)==options.call && words.at(1)==partner)
                selectFirstMessage(words.last());
            lastRx=utc;
        }
        armed=enabled && valid;
        if (!enabled && valid && !callingCq) previewRow=row;
        showTarget();
        show();
        if (!valid) setStatus("Choose a recent decoded station and enter your callsign and grid in Setup.");
        else if (!armed) setStatus(callingCq ? "Preview only · TX Enable is off" :
                                   "Preview only · TX Enable starts this reply");
        else { timer.start(); queue(); }
        if (onSequenceChanged) onSequenceChanged();
    }

    void onTransport(const QJsonObject &event)
    {
        if (!armed || phase!=Busy || replacing) return;
        const QString state=event.value("state").toString();
        if (Ft8Timing::slotMs(event,ft4)!=pendingUtc ||
            event.value("message").toString()!=message->text()) return;
        if (state=="queued" && txRowStart<0)
            setStatus(utcMilliseconds()>=pendingUtc ? "Starting TX in this period"
                                                     : "Queued for "+Ft8Timing::timeAt(pendingUtc)+" UTC");
        if (state=="sending" && txRowStart<0) {
            // The radio has confirmed TX. While Busy, incoming decodes are
            // buffered, so this provisional row stays last until completion.
            txRowStart=history->document()->characterCount()-1;
            setStatus("Transmitting · "+Ft8Timing::timeAt(pendingUtc)+" UTC");
            log(pendingUtc,"TX",message->text());
            history->moveCursor(QTextCursor::End);
            QTextEdit::ExtraSelection active;
            active.cursor=history->textCursor();
            active.cursor.select(QTextCursor::LineUnderCursor);
            active.format.setForeground(QColor("#ffbc85"));
            history->setExtraSelections({active});
        }
        if (state!="sent") return;
        // A last-moment click can select the next over while confirmation
        // for this one is in flight. Keep the logged frequency independent.
        confirmedHz=event.value("hz").toInt(pendingHz);
        if (txRowStart<0) log(pendingUtc,"TX",message->text());
        else finishTxRow(true);
        // A late decode from the listen period before a repeat can still
        // answer the original over. Never advance until 'sent' is confirmed.
        afterTx=attempts>0 ? lastTx : pendingUtc;
        ++attempts; lastTx=pendingUtc;
        if (stage!=Cq && !startedUtc) startedUtc=lastTx;
        if (stage==Report || stage==RogerReport) confirmedReport=sentReport;
        if (stage==Final73 || stage==Rr73) { finishContact(); return; }
        phase=Listening;
        setStatus("Listening for a reply · attempt "+QString::number(attempts)+
                  " of "+QString::number(options.maxAttempts));
        const auto replies=waitingReplies;
        waitingReplies.clear();
        const auto finishedSlot=completedRxSlot;
        completedRxSlot=0;
        for (const auto &row : replies) {
            if (phase!=Listening) break;
            processDecode(row);
        }
        if (finishedSlot) finishRxSlot(finishedSlot);
    }

    void onDecode(const QJsonObject &row)
    {
        if (!armed) {
            if (awaiting73) showSignoff(row);
            return;
        }
        if (phase!=Listening && phase!=Busy) return;
        const qint64 utc=Ft8Timing::slotMs(row,ft4);
        if (!isRxSlot(utc)) return;
        const auto words=row.value("message").toString().simplified().split(' ');
        if (words.size()!=3 || words.first()!=options.call || words.at(1)==options.call) return;
        if (phase==Busy) {
            const auto floor=attempts>0 ? lastTx : pendingUtc;
            if (utc>floor && utc>lastRx && waitingReplies.size()<300 &&
                (stage==Cq || words.at(1)==partner)) waitingReplies.append(row);
            return;
        }
        processDecode(row);
    }

private:
    // Our confirmed RR73 has already completed and logged the contact. Keep
    // only its next two partner periods open for a display-only sign-off.
    void showSignoff(const QJsonObject &row)
    {
        const int period=Ft8Timing::period(ft4);
        const qint64 utc=Ft8Timing::slotMs(row,ft4);
        if (utcMilliseconds()>lastTx+4*period+2500) { awaiting73=false; return; }
        if ((utc!=lastTx+period && utc!=lastTx+3*period) || !isRxSlot(utc)) return;
        const auto text=row.value("message").toString().simplified();
        if (text!=options.call+" "+partner+" 73") return;
        awaiting73=false;
        log(utc,"RX",text);
    }
    bool isRxSlot(qint64 utc) const
    {
        const qint64 age=utcMilliseconds()-utc;
        return utc>0 && ((utc/Ft8Timing::period(ft4))%2==0)!=even && age>=0 && age<=45000;
    }
    void processDecode(const QJsonObject &row)
    {
        const qint64 utc=Ft8Timing::slotMs(row,ft4);
        if (utc<=afterTx || utc<=lastRx || !isRxSlot(utc)) return;
        const auto words=row.value("message").toString().simplified().split(' ');
        if (stage==Cq && Ft8PracticeSettings::validCall(words.at(1)) && row.value("snr").isDouble() &&
            ((words.last()!="RR73" && Ft8PracticeSettings::validGrid(words.last())) || isReport(words.last()))) {
            if (!options.callFirst) {
                if (callers->findText(words.at(1))<0) callers->addItem(words.at(1),QVariant::fromValue(row));
                choosing=true; callers->show(); advance->setText("Answer caller"); advance->show();
                setStatus("Choose a decoded caller"); return;
            }
            acceptCaller(row);
        } else {
            if (words.at(1)!=partner || !respond(words.last(),row)) return;
            lastRx=utc; log(utc,"RX",words.join(' '));
        }
        if (stage==Done) { finishContact(); return; }
        if (options.autoSequence || !nextTail.isEmpty()) queue();
        else manual();
    }

    void finishRxSlot(qint64 utc)
    {
        // Decode rows for this slot are delivered before its completion event.
        if (!armed || choosing || utc<=lastTx || !isRxSlot(utc)) return;
        if (phase==Busy && utc>pendingUtc) { completedRxSlot=qMax(completedRxSlot,utc); return; }
        if (phase!=Listening) return;
        if (attempts>=options.maxAttempts && nextTail.isEmpty()) { haltContact("Attempt limit reached"); return; }
        if (options.autoSequence || !nextTail.isEmpty()) queue();
        else manual();
    }

public:
    void onSlot(double seconds) { finishRxSlot(Ft8Timing::slotMs(seconds,ft4)); }

    void tick()
    {
        if (!armed) return;
        const qint64 nowMs=utcMilliseconds();
        const int period=Ft8Timing::period(ft4);
        // Missing controller confirmation is a fault. Expiry while waiting
        // for the operator or a caller should end just this exchange.
        if ((replacing && nowMs>replaceUntil) || (phase==Busy && nowMs>pendingUtc+period+3000)) {
            stop("Exchange timed out · TX disabled");
            return;
        }
        if ((phase!=Busy && nowMs>deadline) || (phase==Listening && nowMs>lastTx+85000)) {
            haltContact("Exchange timed out");
            return;
        }
        // Some RX periods have no complete decoder block after PTT release.
        // Start the repeat at Mobile's 600 ms scheduling point in that case.
        if (phase==Listening && !choosing && nowMs>=lastTx+2*period-600)
            finishRxSlot(lastTx+period);
    }

    void backendStopped(const QString &reason)
    {
        finishTxRow(false);
        armed=false; phase=Idle; choosing=false;
        clearChoices();
        timer.stop();
        waitingReplies.clear(); completedRxSlot=0;
        haltKey->setEnabled(false); advance->hide(); callers->hide();
        setStatus(reason);
        if (onSequenceChanged) onSequenceChanged();
    }

protected:
    void showEvent(QShowEvent *event) override
    {
        QWidget::showEvent(event);
        if (onPanelVisible) onPanelVisible(true);
    }
    void hideEvent(QHideEvent *event) override
    {
        picker->dismiss();
        previewRequested=false;
        previewRow={};
        if (armed && !returningToList) haltContact("Exchange closed");
        QWidget::hideEvent(event);
        if (onPanelVisible) onPanelVisible(false);
    }
    void closeEvent(QCloseEvent *event) override
    {
        awaiting73=false;
        if (armed) haltContact("Exchange closed");
        QWidget::closeEvent(event);
    }

private:
    enum Phase { Idle, Busy, Listening, Manual };
    enum Stage { Cq, Grid, Report, RogerReport, Rrr, Rr73, Final73, Done };
    bool beforeCommit() const
    {
        // Don't interrupt a keyed message or race the controller at key-up.
        return phase==Busy && txRowStart<0 && utcMilliseconds()+850<pendingUtc;
    }
    bool canPick() const
    {
        return armed && !partner.isEmpty() && !choosing && !replacing &&
               ((stage!=Final73 && stage!=Rr73) || phase!=Busy || beforeCommit());
    }
    void showStatus()
    {
        if (picker->isOpen()) status->setText("Choose one reply for the next TX period");
        else if (!nextTail.isEmpty() && !replacing)
            status->setText((txRowStart>=0 ? QString("Transmitting · ") : QString())+"Next TX · "+nextTail);
        else status->setText(normalStatus);
    }
    void setStatus(const QString &text)
    {
        normalStatus=text;
        picker->sync(canPick(),options.grid.left(4),sentReport,
                     nextTail.isEmpty()?message->text().section(' ',-1):nextTail);
        showStatus();
    }
    void clearChoices()
    {
        previewRequested=false; previewRow={};
        replacing=false; queuedEdit=false;
        nextTail.clear();
        picker->sync(false,{},{},{});
    }
    void pickNext(const QString &tail)
    {
        if (!canPick()) return;
        if (!tail.isEmpty()) {
            if (tail==options.grid.left(4)) nextStage=Grid;
            else if (!sentReport.isEmpty() && tail==sentReport) nextStage=Report;
            else if (!sentReport.isEmpty() && tail=="R"+sentReport) nextStage=RogerReport;
            else if (tail=="RRR") nextStage=Rrr;
            else if (tail=="RR73") nextStage=Rr73;
            else if (tail=="73") nextStage=Final73;
            else return;
        }
        nextTail=tail;
        if (phase==Manual && !tail.isEmpty()) { queue(); return; }
        if (beforeCommit()) {
            const QString proposed=tail.isEmpty() ? originalMessage : prefix()+tail;
            if (proposed!=message->text() && (!tail.isEmpty() || queuedEdit)) {
                replacing=true;
                replaceUntil=utcMilliseconds()+4000;
                setStatus("Updating queued message…");
                send({{"op","cancel_exchange"}});
                return;
            }
            nextTail.clear();
        }
        setStatus(normalStatus);
    }
    static bool isReport(const QString &s)
    {
        static const QRegularExpression report("^[+-][0-9]{2}$");
        return report.match(s).hasMatch() && s.toInt()>=-50 && s.toInt()<=49;
    }
    QString prefix() const { return partner+" "+options.call+" "; }
    void setMessage(Stage next,const QString &text)
    {
        if (stage!=next || message->text()!=text) attempts=0;
        stage=next; message->setText(text);
    }
    void rememberReport(const QJsonObject &row)
    {
        if (sentReport.isEmpty() && row.value("snr").isDouble())
            sentReport=Ft8PracticeQso::report(row.value("snr").toInt());
    }
    void rememberGrid(const QString &tail)
    {
        if (tail!="RR73" && Ft8PracticeSettings::validGrid(tail)) partnerGrid=tail;
    }
    void selectFirstMessage(const QString &tail)
    {
        // A selected row has no completed TX history. Only a locator or
        // signed report warrants starting further into an exchange.
        if (sentReport.isEmpty()) return;
        rememberGrid(tail);
        if (tail!="RR73" && Ft8PracticeSettings::validGrid(tail)) setMessage(Report,prefix()+sentReport);
        else if (isReport(tail)) {
            receivedReport=tail;
            setMessage(RogerReport,prefix()+"R"+sentReport);
        }
    }
    bool respond(const QString &tail,const QJsonObject &row)
    {
        rememberReport(row);
        if (stage==Grid && Ft8PracticeSettings::validGrid(tail) && tail!="RR73" && !sentReport.isEmpty())
            setMessage(Report,prefix()+sentReport);
        else if ((stage==Grid || stage==Report || stage==RogerReport) && isReport(tail) && !sentReport.isEmpty())
            setMessage(RogerReport,prefix()+"R"+sentReport);
        else if ((stage==Report || stage==RogerReport) && tail.startsWith('R') && isReport(tail.mid(1)))
            setMessage(options.useRr73 ? Rr73 : Rrr,prefix()+(options.useRr73 ? "RR73" : "RRR"));
        else if (stage==RogerReport && (tail=="RR73" || tail=="RRR"))
            setMessage(Final73,prefix()+"73");
        else if (stage==Rrr && tail=="73")
            setMessage(Done,"Contact complete");
        else return false;
        rememberGrid(tail);
        if (isReport(tail)) receivedReport=tail;
        else if (tail.startsWith('R') && isReport(tail.mid(1))) receivedReport=tail.mid(1);
        return true;
    }
    void acceptCaller(const QJsonObject &row)
    {
        const auto words=row.value("message").toString().simplified().split(' ');
        partner=words.at(1); rxHz=row.value("hz").toInt();
        if (!options.holdTx) txHz=rxHz;
        lastRx=Ft8Timing::slotMs(row,ft4);
        log(lastRx,"RX",words.join(' '));
        rememberReport(row);
        selectFirstMessage(words.last());
        choosing=false; callers->hide(); showTarget(); manual();
        if (onSequenceChanged) onSequenceChanged();
    }
    void log(qint64 utc,const QString &direction,const QString &words)
    { history->appendPlainText(Ft8Timing::timeAt(utc)+" "+direction+" "+words); }
    void finishTxRow(bool confirmed)
    {
        if (txRowStart<0) return;
        history->setExtraSelections({});
        if (!confirmed) {
            QTextCursor cursor(history->document());
            cursor.setPosition(txRowStart);
            cursor.movePosition(QTextCursor::End,QTextCursor::KeepAnchor);
            cursor.removeSelectedText();
        }
        txRowStart=-1;
    }
    void updateTarget()
    {
        const QString rx=rxHz ? QString("RX %1 Hz   ·   ").arg(rxHz) : QString();
        target->setText(rx+QString("TX %1 Hz   ·   %2 slots").arg(txHz).arg(even?"Even":"Odd"));
    }
    void showTarget()
    {
        heading->setText("TX exchange · "+(partner.isEmpty() ? QString("CQ") : partner));
        updateTarget();
        deadline=utcMilliseconds()+900000;
    }
    void manual()
    {
        phase=Manual; setStatus("Review the next message"); advance->setText("Queue next");
        advance->setVisible(!picker->isOpen());
    }
    void queue()
    {
        if (!armed || !send || phase==Busy) return;
        originalStage=stage;
        originalMessage=message->text();
        originalAttempts=attempts;
        queuedEdit=!nextTail.isEmpty();
        if (queuedEdit) {
            setMessage(nextStage,prefix()+nextTail);
            nextTail.clear();
        }
        if (attempts>=options.maxAttempts) { haltContact("Attempt limit reached"); return; }
        pendingUtc=Ft8Timing::nextSlot(utcMilliseconds(),even,ft4);
        if (pendingUtc<=lastTx) pendingUtc=lastTx+2*Ft8Timing::period(ft4);
        pendingHz=txHz;
        phase=Busy; advance->hide(); callers->hide();
        setStatus("Requesting "+Ft8Timing::timeAt(pendingUtc)+" UTC");
        send(QJsonObject{{"op","send"},{"mode",Ft8Timing::mode(ft4)},{"utc",pendingUtc/1000.0},
                         {"hz",txHz},{"message",message->text()}});
    }
    void finishContact()
    {
        // Omit untargeted CQs and use only reports actually exchanged.
        if (completed && startedUtc && !confirmedReport.isEmpty() && !receivedReport.isEmpty())
            completed(QJsonObject{{"call",partner},{"station",options.call},{"grid",partnerGrid},
                                 {"my_grid",options.grid},{"mode",Ft8Timing::mode(ft4)},{"tx_hz",confirmedHz},
                                 {"start_utc",double(startedUtc/1000)},
                                 {"end_utc",double(qMax(lastTx,utcMilliseconds())/1000)},
                                 {"sent",confirmedReport},{"received",receivedReport}});
        const auto buffered=waitingReplies;
        awaiting73=(stage==Rr73);
        haltContact("Contact complete");
        for (const auto &row : buffered) {
            if (!awaiting73) break;
            showSignoff(row);
        }
    }
    void haltContact(const QString &reason)
    {
        backendStopped(reason);
        if (haltExchange) haltExchange(reason);
    }
    void stop(const QString &reason)
    {
        backendStopped(reason);
        if (disarm) disarm(reason);
    }

    Phase phase=Idle;
    Stage stage=Grid;
    Stage nextStage=Grid,originalStage=Grid;
    NextTxPicker *picker;
    QString normalStatus,nextTail,originalMessage;
    int originalAttempts=0;
    bool queuedEdit=false,replacing=false,previewRequested=false;
    qint64 replaceUntil=0;
    QJsonObject previewRow;
    Ft8PracticeSettings options;
    QString partner,sentReport,partnerGrid,receivedReport,confirmedReport;
    // All internal UTC times use milliseconds. Convert only at IPC boundaries.
    qint64 startedUtc=0;
    QVector<QJsonObject> waitingReplies;
    QTimer timer;
    qint64 completedRxSlot=0;
    int txHz=1500,rxHz=0,pendingHz=0,confirmedHz=0,attempts=0,txRowStart=-1;
    qint64 lastTx=0,afterTx=0,lastRx=0,pendingUtc=0,deadline=0;
    bool ft4=false,even=true,armed=false,choosing=false,returningToList=false,awaiting73=false;
    QLabel *heading,*target,*message,*status;
    QPlainTextEdit *history;
    QComboBox *callers;
    QPushButton *advance,*haltKey;
    std::function<qint64()> utcMilliseconds;
};
