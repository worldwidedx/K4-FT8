#pragma once

#include "practiceqso.h"
#include "nexttx.h"
#include <QtCore/QElapsedTimer>
#include <QtCore/QScopedValueRollback>
#include <QtCore/QTimer>
#include <QtGui/QHideEvent>
#include <QtWidgets/QCheckBox>
#include <QtWidgets/QComboBox>
#include <QtWidgets/QDialog>
#include <QtWidgets/QHBoxLayout>
#include <QtWidgets/QLabel>
#include <QtWidgets/QPlainTextEdit>
#include <QtWidgets/QPushButton>
#include <QtWidgets/QVBoxLayout>
#include <functional>

// A native, parented sheet over the FT8 screen. No transport or audio writer.
class Ft8PracticeExchange final : public QDialog
{
public:
    explicit Ft8PracticeExchange(QWidget *parent)
        : QDialog(parent, Qt::Tool | Qt::FramelessWindowHint | Qt::NoDropShadowWindowHint) {
        setObjectName("k4Ft8Exchange");
        setWindowTitle("FT8 practice exchange");
        setWindowModality(Qt::WindowModal);
        setAttribute(Qt::WA_StyledBackground);
        setStyleSheet(
            "#k4Ft8Exchange {background:#101b26; border:2px solid #436079;}"
            "#k4Ft8Exchange QLabel, #k4Ft8Exchange QCheckBox {background:transparent; color:#e5edf4; border:0; font:17px sans-serif;}"
            "#k4Ft8Exchange QLabel#k4Ft8ExchangeTitle {color:white; font:bold 23px sans-serif;}"
            "#k4Ft8Exchange QLabel#k4Ft8ExchangeStatus {color:#8ee7c2; font:bold 18px sans-serif;}"
            "#k4Ft8Exchange QLabel#k4Ft8ExchangeMessage {background:#0a1119; color:white; padding:7px; font:bold 25px sans-serif;}"
            "#k4Ft8Exchange QPushButton, #k4Ft8Exchange QComboBox {background:#273e50; color:white; border:1px solid #668399;"
            " padding:4px 12px; border-radius:4px; font:bold 16px sans-serif;}"
            "#k4Ft8Exchange QPushButton:pressed {background:#42667e;}"
            "#k4Ft8Exchange QPushButton:disabled {background:#1d2d3a; color:#8198aa;}"
            "#k4Ft8Exchange QPlainTextEdit {background:#0c141e; color:#d4e0e8; border:1px solid #344b5e; font:16px monospace;}");
        auto *layout = new QVBoxLayout(this);
        layout->setContentsMargins(14,12,14,12);
        layout->setSpacing(6);
        auto *header = new QHBoxLayout;
        layout->addLayout(header);
        title = label("FT8 exchange · Practice","k4Ft8ExchangeTitle");
        header->addWidget(title,1);
        auto *back = button("Back","k4Ft8ExchangeBack");
        header->addWidget(back);
        target = label(QString(),"k4Ft8ExchangeTarget"); layout->addWidget(target);
        readings = label(QString(),"k4Ft8ExchangeReports"); layout->addWidget(readings);
        auto *messageLabel = label("Next message","k4Ft8ExchangeMessageLabel"); layout->addWidget(messageLabel);
        next = label(QString(),"k4Ft8ExchangeMessage"); layout->addWidget(next);
        status = label(QString(),"k4Ft8ExchangeStatus"); layout->addWidget(status);
        log = new QPlainTextEdit(this);
        log->setObjectName("k4Ft8ExchangeHistory");
        log->setReadOnly(true);
        log->setFocusPolicy(Qt::NoFocus);
        log->setPlaceholderText("Simulated TX and RX messages appear here.");
        layout->addWidget(log,1);
        picker = new NextTxPicker(this,"k4Practice");
        layout->addWidget(picker,1);
        auto *controls = new QHBoxLayout;
        layout->addLayout(controls);
        picker->addControls(controls);
        responses = new QCheckBox("Simulate replies",this);
        responses->setObjectName("k4Ft8PracticeReplies"); controls->addWidget(responses);
        controls->addStretch();
        callers = new QComboBox(this); callers->setObjectName("k4Ft8PracticeCallers"); controls->addWidget(callers);
        stepButton = button("Queue next","k4Ft8ExchangeAdvance"); controls->addWidget(stepButton);
        haltButton = button("Halt","k4Ft8ExchangeHalt"); controls->addWidget(haltButton);
        disableButton = button("TX Disable","k4Ft8ExchangeDisable"); controls->addWidget(disableButton);

        picker->onOpen = [this](bool open) {
            log->setVisible(!open);
            responses->setVisible(!open);
            refreshChoices(QDateTime::currentMSecsSinceEpoch(),open);
        };
        picker->onPick = [this](const QString &tail) {
            const qint64 now = QDateTime::currentMSecsSinceEpoch();
            if (isVisible() && run.pickNext(tail,now)) refresh(now);
        };
        connect(back,&QPushButton::clicked,this,[this] {
            QScopedValueRollback<bool> navigation(returningToList,true);
            hide();
        });
        connect(haltButton,&QPushButton::clicked,this,[this] { halt(); });
        connect(disableButton,&QPushButton::clicked,this,[this] {
            halt(); close();
            if (onDisable) onDisable();
        });
        connect(responses,&QCheckBox::toggled,this,[this](bool checked) { run.simulateReplies = checked; });
        connect(stepButton,&QPushButton::clicked,this,[this] {
            const auto now = QDateTime::currentMSecsSinceEpoch();
            if (run.state == Ft8PracticeQso::State::ChooseCaller) run.chooseCaller(callers->currentText(),now);
            else run.useManualReply(now);
            refresh(now);
        });
        timer.setInterval(150);
        timer.setTimerType(Qt::PreciseTimer);
        connect(&timer,&QTimer::timeout,this,[this] {
            const qint64 now = QDateTime::currentMSecsSinceEpoch();
            if (qAbs((now - clockAnchor) - elapsed.elapsed()) > 1000)
                run.halt("UTC clock changed · practice halted");
            else run.tick(now);
            refresh(now);
        });
    }
    std::function<void()> onDisable;
    std::function<void()> onSequenceChanged;
    bool isRunning() const { return run.running(); }
    void setFt4(bool value) {
        if (isRunning() || ft4==value) return;
        ft4=value;
        title->setText(Ft8Timing::mode(ft4)+" exchange · Practice");
        setWindowTitle(title->text());
    }
    bool hasReplyPreview() const { return isVisible() && run.ft4==ft4 && run.replyPreview(); }
    // The parent snapshots hasReplyPreview() on the header button press.
    // Its normal practice checks briefly close the preview before arming.
    void startPreview() {
        if (run.ft4!=ft4 || !run.replyPreview()) return;
        const auto settings = Ft8PracticeSettings::load();
        if (run.myCall != settings.call || run.myGrid != settings.grid ||
            run.autoSequence != settings.autoSequence || run.callFirst != settings.callFirst ||
            run.useRr73 != settings.useRr73 || run.maxAttempts != settings.maxAttempts ||
            holdTx != settings.holdTx) return;
        openRun(true);
    }
    int transmitHz() const { return run.txHz; }
    void setTransmitHz(int hz) {
        run.txHz=qBound(100,hz,3200);
        updateTarget();
    }
    void halt() {
        run.halt();
        refresh(QDateTime::currentMSecsSinceEpoch());
    }
    void openReply(const QJsonObject &decode, int txHz, const Ft8PracticeSettings &settings, bool enabled) {
        configure(txHz,settings);
        run.prepareReply(decode,settings.holdTx);
        openRun(enabled);
    }
    void openCq(int txHz, const Ft8PracticeSettings &settings, bool enabled) {
        configure(txHz,settings);
        run.prepareCq();
        openRun(enabled);
    }

protected:
    void hideEvent(QHideEvent *event) override {
        picker->dismiss();
        if (!returningToList) halt();
        QDialog::hideEvent(event);
    }

private:
    QLabel *label(const QString &text, const char *name) {
        auto *result = new QLabel(text,this);
        result->setObjectName(name); result->setTextFormat(Qt::PlainText);
        return result;
    }
    QPushButton *button(const QString &text,const char *name) {
        auto *result = new QPushButton(text,this);
        result->setObjectName(name); result->setAutoDefault(false); result->setMinimumHeight(40);
        return result;
    }
    void configure(int txHz,const Ft8PracticeSettings &settings) {
        timer.stop();
        if (isVisible()) hide();
        picker->dismiss();
        run = Ft8PracticeQso();
        run.ft4 = ft4;
        run.myCall = settings.call; run.myGrid = settings.grid;
        run.txHz = txHz; run.even = settings.cqEven;
        run.autoSequence = settings.autoSequence; run.callFirst = settings.callFirst;
        run.useRr73 = settings.useRr73; run.maxAttempts = qBound(1,settings.maxAttempts,20);
        holdTx = settings.holdTx;
        run.setHoldCqTx(settings.holdTx);
        responses->setChecked(true);
        callers->clear(); callers->addItems(run.virtualCallers());
        log->clear(); lastHistory.clear();
    }
    void openRun(bool enabled) {
        if (isVisible()) hide();
        clockAnchor = QDateTime::currentMSecsSinceEpoch(); elapsed.start();
        run.begin(enabled,clockAnchor);
        // Keep the existing main header accessible from a disarmed preview.
        setWindowModality(enabled ? Qt::WindowModal : Qt::NonModal);
        if (run.replyPreview()) run.status = "Preview only · TX Enable starts this practice reply";
        disableButton->setVisible(enabled);
        QWidget *panel = parentWidget();
        const QSize size(qMin(880,panel->width()-20),qMin(448,panel->height()-20));
        setGeometry(QRect(panel->mapToGlobal(QPoint((panel->width()-size.width())/2,
                                                   (panel->height()-size.height())/2)),size));
        refresh(clockAnchor);
        show(); raise(); activateWindow();
        if (run.running()) timer.start();
    }
    void updateTarget() {
        const QString station = run.partner.isEmpty() ? QString("CQ") : run.partner;
        const QString rx = run.rxHz ? QString::number(run.rxHz) : QString("—");
        target->setText(QString("%1   ·   RX %2 Hz   ·   TX %3 Hz   ·   %4 slots")
                        .arg(station,rx).arg(run.txHz).arg(run.even ? "Even" : "Odd"));
    }
    void refreshChoices(qint64 now,bool open) {
        const auto state = run.state;
        const bool choosing = state == Ft8PracticeQso::State::ChooseCaller;
        callers->setVisible(!open && choosing);
        stepButton->setVisible(!open && (choosing || state == Ft8PracticeQso::State::Manual));
        stepButton->setText(choosing ? "Answer caller" : "Queue next");
        status->setText(open ? "Choose one reply for the next TX period" : run.clockStatus(now));
    }
    void refresh(qint64 now) {
        picker->sync(run.canPickNext(),run.myGrid.left(4),run.sentReport,run.selectedTail());
        refreshChoices(now,picker->isOpen());
        haltButton->setEnabled(run.running());
        responses->setEnabled(run.running());
        updateTarget();
        readings->setText(QString("Our report  %1       Their report  %2       Attempts  %3 / %4")
                          .arg(run.sentReport.isEmpty() ? QString("—") : run.sentReport,
                               run.receivedReport.isEmpty() ? QString("—") : run.receivedReport)
                          .arg(run.attempts).arg(run.maxAttempts));
        next->setText(run.nextMessage);
        if (lastHistory != run.history) {
            lastHistory = run.history;
            log->setPlainText(run.history.join('\n'));
            log->moveCursor(QTextCursor::End);
        }
        if (!run.running()) timer.stop();
        if (onSequenceChanged) onSequenceChanged();
    }
    Ft8PracticeQso run;
    QTimer timer;
    QElapsedTimer elapsed;
    qint64 clockAnchor = 0;
    bool returningToList = false, holdTx = true, ft4 = false;
    QStringList lastHistory;
    QLabel *title, *target, *readings, *next, *status;
    QComboBox *callers;
    QCheckBox *responses;
    QPlainTextEdit *log;
    NextTxPicker *picker;
    QPushButton *stepButton, *haltButton, *disableButton;
};
