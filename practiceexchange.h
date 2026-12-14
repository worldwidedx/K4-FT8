#pragma once

#include "practiceqso.h"
#include "nexttx.h"
#include <QtCore/QElapsedTimer>
#include <QtCore/QScopedValueRollback>
#include <QtCore/QTimer>
#include <QtGui/QHideEvent>
#include <QtWidgets/QCheckBox>
#include <QtWidgets/QComboBox>
#include <QtWidgets/QWidget>
#include <QtGui/QCloseEvent>
#include <QtGui/QShowEvent>
#include <QtWidgets/QHBoxLayout>
#include <QtWidgets/QLabel>
#include <QtWidgets/QPlainTextEdit>
#include <QtWidgets/QPushButton>
#include <QtWidgets/QVBoxLayout>
#include <functional>

// Shares the RX layout with LiveExchange. No transport or audio writer.
class Ft8PracticeExchange final : public QWidget
{
public:
    explicit Ft8PracticeExchange(QWidget *parent)
        : QWidget(parent) {
        setObjectName("k4Ft8Exchange");
        setAttribute(Qt::WA_StyledBackground);
        setSizePolicy(QSizePolicy::Ignored,QSizePolicy::Expanding);
        setStyleSheet("#k4Ft8Exchange {background:#101b26;border:1px solid #435666;}"
            "#k4Ft8Exchange QCheckBox {color:#d9e6ee;font:15px sans-serif;}"
            "#k4Ft8Exchange QCheckBox::indicator {width:20px;height:20px;}"
            "#k4Ft8Exchange QLabel {color:#d9e6ee;font:15px sans-serif;background:transparent;}"
            "#k4Ft8Exchange #k4Ft8ExchangeTitle {color:#fff;font:bold 18px sans-serif;}"
            "#k4Ft8Exchange #k4Ft8ExchangeMessage {color:#fff;font:bold 21px sans-serif;}"
            "#k4Ft8Exchange #k4Ft8ExchangeStatus {color:#8ee7c2;font:16px sans-serif;}"
            "#k4Ft8Exchange QPushButton,#k4Ft8Exchange QComboBox {background:#284152;color:white;"
            "font:bold 15px sans-serif;padding:2px 8px;border:1px solid #768c9e;border-radius:4px;}"
            "#k4Ft8Exchange QPushButton#k4Ft8ExchangeHalt {background:#623329;border-color:#b37860;}"
            "#k4Ft8Exchange QPushButton:disabled {background:#1c2933;color:#82919b;border-color:#40505b;}"
            "#k4Ft8Exchange QPlainTextEdit {background:#0b151e;color:#c9dbe6;"
            "border:1px solid #314352;font:19px monospace;}");
        auto *layout=new QVBoxLayout(this);
        layout->setContentsMargins(9,6,9,6);
        layout->setSpacing(3);
        auto *header=new QHBoxLayout;
        layout->addLayout(header);
        title = label("Practice","k4Ft8ExchangeTitle");
        header->addWidget(title,1);
        disableButton = button("TX Disable","k4Ft8ExchangeDisable");
        header->addWidget(disableButton);
        auto *back = button("Hide","k4Ft8ExchangeBack");
        back->setMinimumWidth(52);
        back->setToolTip("Expand the receive list and keep the simulation running");
        header->addWidget(back);
        target = label(QString(),"k4Ft8ExchangeTarget"); layout->addWidget(target);
        readings = label(QString(),"k4Ft8ExchangeReports"); layout->addWidget(readings);
        next = label(QString(),"k4Ft8ExchangeMessage"); layout->addWidget(next);
        status = label(QString(),"k4Ft8ExchangeStatus"); layout->addWidget(status);
        log = new QPlainTextEdit(this);
        log->setObjectName("k4Ft8ExchangeHistory");
        log->setReadOnly(true);
        log->document()->setDocumentMargin(2);
        log->setSizePolicy(QSizePolicy::Ignored,QSizePolicy::Ignored);
        log->setMinimumHeight(25);
        log->setFocusPolicy(Qt::NoFocus);
        log->setPlaceholderText("Simulated TX and RX messages appear here.");
        layout->addWidget(log,1);
        picker = new NextTxPicker(this,"k4Practice");
        layout->addWidget(picker,1);
        auto *controls = new QHBoxLayout;
        layout->addLayout(controls);
        controls->setSpacing(5);
        picker->addControls(controls);
        responses = new QCheckBox("Simulate replies",this);
        responses->setObjectName("k4Ft8PracticeReplies"); controls->addWidget(responses);
        controls->addStretch();
        callers = new QComboBox(this); callers->setObjectName("k4Ft8PracticeCallers");
        callers->setMinimumContentsLength(5);
        callers->setSizeAdjustPolicy(QComboBox::AdjustToMinimumContentsLengthWithIcon);
        callers->setMinimumHeight(36);
        controls->addWidget(callers);
        stepButton = button("Queue next","k4Ft8ExchangeAdvance"); controls->addWidget(stepButton);
        haltButton = button("Halt","k4Ft8ExchangeHalt"); controls->addWidget(haltButton);
        haltButton->setMinimumWidth(60);

        picker->onOpen = [this](bool open) {
            log->setVisible(!open);
            if (!open) log->moveCursor(QTextCursor::End);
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
        connect(haltButton,&QPushButton::clicked,this,[this] { close(); });
        connect(disableButton,&QPushButton::clicked,this,[this] {
            close();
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
        hide();
    }
    std::function<void(bool)> onPanelVisible;
    QString contact() const { return run.partner; }
    std::function<void()> onDisable;
    std::function<void()> onSequenceChanged;
    bool isRunning() const { return run.running(); }
    void setFt4(bool value) {
        if (isRunning() || ft4==value) return;
        ft4=value;
        auto font=log->font();
        font.setLetterSpacing(QFont::AbsoluteSpacing,ft4 ? -0.5 : 0);
        log->setFont(font);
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
    void showEvent(QShowEvent *event) override {
        QWidget::showEvent(event);
        if (onPanelVisible) onPanelVisible(true);
    }
    void hideEvent(QHideEvent *event) override {
        picker->dismiss();
        if (!returningToList && isRunning()) halt();
        QWidget::hideEvent(event);
        if (onPanelVisible) onPanelVisible(false);
    }
    void closeEvent(QCloseEvent *event) override {
        if (isRunning()) halt();
        QWidget::closeEvent(event);
    }

private:
    QLabel *label(const QString &text, const char *name) {
        auto *result = new QLabel(text,this);
        result->setObjectName(name); result->setTextFormat(Qt::PlainText);
        result->setWordWrap(true);
        return result;
    }
    QPushButton *button(const QString &text,const char *name) {
        auto *result = new QPushButton(text,this);
        result->setObjectName(name); result->setAutoDefault(false); result->setMinimumHeight(36);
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
        if (run.replyPreview()) run.status = "Preview only · TX Enable starts the reply";
        disableButton->setVisible(enabled);
        refresh(clockAnchor);
        show();
        if (run.running()) timer.start();
    }
    void updateTarget() {
        const QString station = run.partner.isEmpty() ? QString("CQ") : run.partner;
        title->setText("Practice · "+station);
        const QString rx = run.rxHz ? QString("RX %1 Hz   ·   ").arg(run.rxHz) : QString();
        target->setText(rx+QString("TX %1 Hz   ·   %2 slots").arg(run.txHz).arg(run.even ? "Even" : "Odd"));
    }
    void refreshChoices(qint64 now,bool open) {
        const auto state = run.state;
        const bool choosing = state == Ft8PracticeQso::State::ChooseCaller;
        responses->setVisible(!open && !choosing && state!=Ft8PracticeQso::State::Manual);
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
        readings->setText(QString("Sent %1   ·   Rcvd %2   ·   Attempts %3 / %4")
                          .arg(run.sentReport.isEmpty() ? QString("—") : run.sentReport,
                               run.receivedReport.isEmpty() ? QString("—") : run.receivedReport)
                          .arg(run.attempts).arg(run.maxAttempts));
        next->setText(run.nextMessage);
        if (lastHistory != run.history) {
            lastHistory = run.history;
            // Practice is identified in the title and status. Use the same
            // compact time, direction and message columns as the live panel.
            auto rows=run.history;
            for (auto &row : rows) row.replace("   Sim TX   "," TX ").replace("   Sim RX   "," RX ");
            log->setPlainText(rows.join('\n'));
            log->moveCursor(QTextCursor::End);
        }
        const bool sending=run.state==Ft8PracticeQso::State::Transmitting;
        if (sending && log->extraSelections().isEmpty()) {
            QTextEdit::ExtraSelection active;
            active.cursor=log->textCursor();
            active.cursor.movePosition(QTextCursor::End);
            active.cursor.select(QTextCursor::BlockUnderCursor);
            active.format.setForeground(QColor("#ffbc85"));
            log->setExtraSelections({active});
        } else if (!sending && !log->extraSelections().isEmpty()) log->setExtraSelections({});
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
