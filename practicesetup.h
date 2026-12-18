#pragma once

#include "logbookpage.h"
#include "passwordpage.h"
#include "practicesettings.h"
#include "stockpage.h"
#include "updatepage.h"
#include <QtCore/QElapsedTimer>
#include <QtCore/QEvent>
#include <QtCore/QTimer>
#include <QtGui/QHideEvent>
#include <QtWidgets/QButtonGroup>
#include <QtWidgets/QCheckBox>
#include <QtWidgets/QGridLayout>
#include <QtWidgets/QLabel>
#include <QtWidgets/QLineEdit>
#include <QtWidgets/QProgressBar>
#include <QtWidgets/QPushButton>
#include <QtWidgets/QSpinBox>
#include <QtWidgets/QStackedWidget>
#include <QtWidgets/QVBoxLayout>
#include <functional>

enum class Ft8CalibrationState { Unknown, Missing, Mismatch, Measured };

// A child of ReceivePage's native surface. Touch input and all setup pages
// stay in that surface, including when a panadapter is drawing underneath it.
class Ft8PracticeSetup final : public QWidget
{
public:
    Ft8PracticeSetup(QWidget *parent, std::function<qint64()> dialHz, std::function<void()> onClose,
                     int headerKeyWidth=113)
        : QWidget(parent), dialHz(dialHz), closeSetup(onClose)
    {
        setObjectName("k4PracticeSetup");
        setAttribute(Qt::WA_StyledBackground, true);
        setFocusPolicy(Qt::StrongFocus);
        setStyleSheet(
            "QWidget#k4PracticeSetup {background:#0b121a;}"
            "QWidget#k4PracticeSetup QLabel {font:18px sans-serif;color:#e4edf3;background:transparent;}"
            "QWidget#k4PracticeSetup QLabel#k4SetupTitle {font:bold 30px sans-serif;}"
            "QWidget#k4PracticeSetup QLabel#k4SetupMode {font:bold 16px sans-serif;color:#78dfbc;}"
            "QWidget#k4PracticeSetup QPushButton {font:bold 17px sans-serif;color:#e4edf3;background:#1a2938;"
            "border:1px solid #3a5368;border-radius:5px;padding:5px 9px;min-height:30px;}"
            "QWidget#k4PracticeSetup QPushButton#k4SetupBack {min-height:42px;}"
            "QWidget#k4PracticeSetup QPushButton:checked {background:#22536c;border-color:#79dccc;}"
            "QWidget#k4PracticeSetup QPushButton:pressed {background:#315b73;}"
            "QWidget#k4PracticeSetup QPushButton:disabled {color:#8493a1;background:#141d27;}"
            "QWidget#k4PracticeSetup QLineEdit,QWidget#k4PracticeSetup QSpinBox {background:#101e2a;color:white;"
            "font:22px sans-serif;border:1px solid #526a7e;border-radius:4px;padding:6px;}"
            "QWidget#k4PracticeSetup QLineEdit:focus {border:2px solid #78dfbc;}"
            "QWidget#k4PracticeSetup QCheckBox {color:#e4edf3;font:19px sans-serif;spacing:10px;}"
            "QWidget#k4PracticeSetup QCheckBox::indicator {width:22px;height:22px;border:2px solid #658095;"
            "background:#101e2a;border-radius:4px;}"
            "QWidget#k4PracticeSetup QCheckBox::indicator:checked {background:#78dfbc;border-color:#78dfbc;}"
            "QWidget#k4PracticeSetup QProgressBar {color:white;background:#101e2a;border:1px solid #526a7e;"
            "font:bold 16px sans-serif;text-align:center;min-height:28px;}"
            "QWidget#k4PracticeSetup QProgressBar::chunk {background:#297864;}");

        auto *layout = new QVBoxLayout(this);
        layout->setContentsMargins(16,16,16,16);
        layout->setSpacing(12);
        auto *top = new QHBoxLayout;
        back = button("Back", "k4SetupBack", this);
        back->setFixedSize(headerKeyWidth,54);
        connect(back,&QPushButton::clicked,this,[this]{ dismiss(); });
        top->addWidget(back);
        top->addSpacing(10);
        top->addWidget(text("FT8/FT4 Setup", "k4SetupTitle", this));
        top->addStretch();
        modeLabel=text("PRACTICE", "k4SetupMode", this);
        top->addWidget(modeLabel);
        layout->addLayout(top);

        auto *body = new QHBoxLayout;
        body->setSpacing(18);
        auto *nav = new QVBoxLayout;
        nav->setSpacing(8);
        pages = new QStackedWidget(this);
        buildStation();
        buildSequence();
        buildCalibration();
        pages->addWidget(new Ft8LogbookPage(pages));
        pages->addWidget(new Ft8PasswordPage(pages));
        updater = new Ft8UpdatePage(pages);
        pages->addWidget(updater);
        updater->onCancel = [this] { select(0); };
        updater->onBusyChanged = [this] { updateNavigation(); };
        stock = new Ft8StockPage(pages);
        pages->addWidget(stock);
        stock->onCancel = [this] { select(0); };
        stock->onBusyChanged = [this] { updateNavigation(); };
        group = new QButtonGroup(this);
        group->setExclusive(true);
        const QStringList labels{"Station Setup","TX Sequencing","TX Audio Calibration","Logbook","Remote Password",
                                 "Update from Front USB","Uninstall FT8/FT4"};
        const QStringList ids{"k4SetupStation","k4SetupSequence","k4SetupCalibration","k4SetupLogbook","k4SetupPassword",
                              "k4SetupUpdate","k4SetupStock"};
        for (int i=0; i<labels.size(); ++i) {
            auto *key = button(labels.at(i),ids.at(i),this);
            key->setFixedWidth(238);
            key->setMinimumHeight(44);
            key->setCheckable(true);
            group->addButton(key,i);
            nav->addWidget(key);
            connect(key,&QPushButton::clicked,this,[this,i]{ select(i); });
        }
        nav->addStretch();
        body->addLayout(nav);
        body->addWidget(pages,1);
        layout->addLayout(body,1);
        connect(&calibrationTick,&QTimer::timeout,this,[this]{ updateCalibration(); });
        calibrationTick.setInterval(250);
        hide();
    }

    std::function<void()> onSaved;
    std::function<void()> startMeasurement, stopMeasurement;
    void setLive(bool enabled)
    {
        live=enabled;
        modeLabel->setText(pages->currentWidget()==updater ? "USB UPDATE" :
                           pages->currentWidget()==stock ? "UNINSTALL" : live ? "LIVE RF" : "PRACTICE");
        setCalibrationType(true);
    }
    void liveStatus(bool available, bool measuring, Ft8CalibrationState state,
                    const QString &band, const QString &message, int alc)
    {
        backendAvailable=available;
        liveMeasuring=measuring;
        liveState=state;
        liveBand=band;
        liveText=message;
        liveAlc=alc;
        updateNavigation();
        if (isVisible() && pages->currentIndex()==2 && useTest) updateCalibration();
    }
    void openMenu() { showSection(0); }
    void openStation() { showSection(0); }
    void openCalibration() { showSection(2); }

protected:
    bool eventFilter(QObject *object,QEvent *event) override
    {
        if (event->type()==QEvent::FocusIn && (object==callEdit || object==gridEdit))
            activeInput = static_cast<QLineEdit *>(object);
        if (object==parentWidget() && event->type()==QEvent::Resize && isVisible())
            setGeometry(parentWidget()->rect());
        return QWidget::eventFilter(object,event);
    }

    void hideEvent(QHideEvent *event) override
    {
        if (liveMeasuring && stopMeasurement) stopMeasurement();
        calibrationTick.stop();
        runningBand.clear();
        QWidget::hideEvent(event);
    }

private:
    void updateNavigation()
    {
        const bool canNavigate=!liveMeasuring && !stock->busy() && !updater->busy();
        back->setEnabled(canNavigate);
        for (auto *tab : group->buttons()) tab->setEnabled(canNavigate);
        measurementChoice->setEnabled(canNavigate);
        simulationChoice->setEnabled(canNavigate);
    }

    static QPushButton *button(const QString &value,const QString &name,QWidget *parent)
    {
        auto *b = new QPushButton(value,parent);
        b->setObjectName(name);
        return b;
    }

    static QLabel *text(const QString &value,const QString &name,QWidget *parent)
    {
        auto *l = new QLabel(value,parent);
        l->setTextFormat(Qt::PlainText);
        l->setObjectName(name);
        return l;
    }

    void showSection(int index)
    {
        setGeometry(parentWidget()->rect());
        parentWidget()->installEventFilter(this);
        select(index);
        show();
        raise();
        if (index==0) callEdit->setFocus();
        else setFocus();
    }

    void select(int index)
    {
        if (stock->busy() || updater->busy() || (liveMeasuring && index!=2)) return;
        // A tab change discards an unfinished calibration. Previously saved
        // bands stay in the JSON file until a full simulated run succeeds.
        runningBand.clear();
        calibrationTick.stop();
        QString error;
        initial = Ft8PracticeSettings::load(&error);
        pages->setCurrentIndex(index);
        modeLabel->setText(pages->currentWidget()==updater ? "USB UPDATE" :
                           pages->currentWidget()==stock ? "UNINSTALL" : index==3 ? "LIVE LOG" :
                           index==2 && useTest ? "K4 TEST" : live ? "LIVE RF" : "PRACTICE");
        group->button(index)->setChecked(true);
        if (index==0) {
            callEdit->setText(initial.call);
            gridEdit->setText(initial.grid);
            stationStatus->setText(error);
            activeInput = callEdit;
            refreshPreview();
        } else if (index==1) {
            hold->setChecked(initial.holdTx);
            automatic->setChecked(initial.autoSequence);
            first->setChecked(initial.callFirst);
            rr73->setChecked(initial.useRr73);
            (initial.cqEven ? cqEven : cqOdd)->setChecked(true);
            maxAttempts->setValue(initial.maxAttempts);
            sequenceStatus->setText(error);
        } else if (index==2) {
            if (useTest || live) setCalibrationType(true);
            shownBand.clear();
            calibrationNotice.clear();
            calibrationTick.start();
            updateCalibration();
        }
    }

    void dismiss()
    {
        if (liveMeasuring || stock->busy() || updater->busy()) return;
        hide();
        if (closeSetup) closeSetup();
    }

    void buildStation()
    {
        auto *page = new QWidget(pages);
        auto *layout = new QVBoxLayout(page);
        layout->setContentsMargins(0,0,0,0);
        layout->setSpacing(7);
        auto *fields = new QGridLayout;
        fields->addWidget(text("My callsign","",page),0,0);
        fields->addWidget(text("My grid","",page),0,1);
        callEdit = new QLineEdit(page);
        gridEdit = new QLineEdit(page);
        callEdit->setObjectName("k4SetupCall");
        gridEdit->setObjectName("k4SetupGrid");
        gridEdit->setPlaceholderText("Callsign");
        gridEdit->setPlaceholderText("4 or 6 characters");
        for (auto *edit : {callEdit,gridEdit}) {
            edit->installEventFilter(this);
            edit->setInputMethodHints(Qt::ImhUppercaseOnly | Qt::ImhNoPredictiveText);
            connect(edit,&QLineEdit::textChanged,this,[this]{ refreshPreview(); });
        }
        fields->addWidget(callEdit,1,0);
        fields->addWidget(gridEdit,1,1);
        layout->addLayout(fields);
        preview = text("","k4SetupCqPreview",page);
        layout->addWidget(preview);
        stationStatus = text("","k4SetupStationStatus",page);
        stationStatus->setWordWrap(true);
        layout->addWidget(stationStatus);

        const QStringList rows{"1234567890","QWERTYUIOP","ASDFGHJKL/","ZXCVBNM"};
        for (int i=0; i<rows.size(); ++i) {
            auto *line = new QHBoxLayout;
            line->setSpacing(5);
            for (const auto ch : rows.at(i)) {
                const QString keyText(ch);
                auto *key = button(keyText, "k4SetupKey"+keyText, page);
                key->setFocusPolicy(Qt::NoFocus);
                line->addWidget(key,1);
                connect(key,&QPushButton::clicked,this,[this,keyText]{
                    if (activeInput) activeInput->insert(keyText);
                });
            }
            if (i==rows.size()-1) {
                auto *erase = button("Backspace","k4SetupKeyBackspace",page);
                erase->setFocusPolicy(Qt::NoFocus);
                line->addWidget(erase,3);
                connect(erase,&QPushButton::clicked,this,[this]{
                    if (activeInput) activeInput->backspace();
                });
            }
            layout->addLayout(line);
        }
        layout->addStretch();
        auto *actions = new QHBoxLayout;
        auto *save = button("Save","k4SetupStationSave",page);
        auto *cancel = button("Cancel","k4SetupStationCancel",page);
        actions->addWidget(save);
        actions->addWidget(cancel);
        actions->addStretch();
        layout->addLayout(actions);
        connect(save,&QPushButton::clicked,this,[this]{ saveStation(); });
        connect(cancel,&QPushButton::clicked,this,[this]{ select(0); });
        connect(callEdit,&QLineEdit::returnPressed,this,[this]{ gridEdit->setFocus(); });
        connect(gridEdit,&QLineEdit::returnPressed,this,[this]{ saveStation(); });
        pages->addWidget(page);
    }

    void refreshPreview()
    {
        if (!preview) return;
        const auto call = callEdit->text().trimmed().toUpper();
        const auto grid = gridEdit->text().trimmed().toUpper();
        preview->setText(Ft8PracticeSettings::validCall(call) && Ft8PracticeSettings::validGrid(grid)
            ? "CQ preview   CQ "+call+" "+grid.left(4) : "Enter your callsign and grid to preview your CQ.");
    }

    void saveStation()
    {
        const QString call = callEdit->text().trimmed().toUpper();
        const QString grid = gridEdit->text().trimmed().toUpper();
        if (!call.isEmpty() && !Ft8PracticeSettings::validCall(call)) {
            stationStatus->setText("Use a callsign with 3–11 characters, a letter and a digit.");
            callEdit->setFocus();
            return;
        }
        if (!grid.isEmpty() && !Ft8PracticeSettings::validGrid(grid)) {
            stationStatus->setText("Enter a 4- or 6-character Maidenhead grid, such as FN42 or FN42AB.");
            gridEdit->setFocus();
            return;
        }
        QJsonObject changed;
        if (call!=initial.call) changed.insert("call",call);
        if (grid!=initial.grid) changed.insert("grid",grid);
        QString error;
        if (!Ft8PracticeSettings::merge("station",changed,error)) {
            stationStatus->setText(error);
            return;
        }
        select(0);
        stationStatus->setText("Station saved");
        if (onSaved) onSaved();
    }

    void buildSequence()
    {
        auto *page = new QWidget(pages);
        auto *layout = new QVBoxLayout(page);
        layout->setContentsMargins(0,0,0,0);
        layout->setSpacing(8);
        const auto check = [&](const QString &label, const QString &id) {
            auto *box = new QCheckBox(label,page);
            box->setObjectName(id);
            box->setMinimumHeight(39);
            layout->addWidget(box);
            return box;
        };
        hold = check("Hold TX frequency when selecting a station","k4SetupHoldTx");
        automatic = check("Auto sequence replies","k4SetupAutoSequence");
        first = check("Answer first caller to my CQ","k4SetupCallFirst");
        rr73 = check("Use RR73 for the final acknowledgment","k4SetupRr73");
        auto *timing = new QHBoxLayout;
        timing->addWidget(text("Default CQ slots","",page));
        auto *parity = new QButtonGroup(page);
        parity->setExclusive(true);
        cqEven = button("Even","k4SetupCqEven",page);
        cqOdd = button("Odd","k4SetupCqOdd",page);
        for (auto *key : {cqEven,cqOdd}) {
            key->setCheckable(true);
            key->setMinimumHeight(44);
            parity->addButton(key);
            timing->addWidget(key,1);
        }
        layout->addLayout(timing);
        auto *attempts = new QHBoxLayout;
        attempts->addWidget(text("Maximum attempts per message","",page));
        auto *minus = button("−","k4SetupAttemptsDown",page);
        auto *plus = button("+","k4SetupAttemptsUp",page);
        maxAttempts = new QSpinBox(page);
        maxAttempts->setObjectName("k4SetupMaxAttempts");
        maxAttempts->setRange(1,20);
        maxAttempts->setButtonSymbols(QAbstractSpinBox::NoButtons);
        maxAttempts->setFixedWidth(64);
        maxAttempts->setAlignment(Qt::AlignCenter);
        attempts->addWidget(minus);
        attempts->addWidget(maxAttempts);
        attempts->addWidget(plus);
        attempts->addStretch();
        layout->addLayout(attempts);
        connect(minus,&QPushButton::clicked,maxAttempts,&QSpinBox::stepDown);
        connect(plus,&QPushButton::clicked,maxAttempts,&QSpinBox::stepUp);
        sequenceStatus = text("","k4SetupSequenceStatus",page);
        sequenceStatus->setWordWrap(true);
        layout->addWidget(sequenceStatus);
        layout->addStretch();
        auto *actions = new QHBoxLayout;
        auto *save = button("Save","k4SetupSequenceSave",page);
        auto *cancel = button("Cancel","k4SetupSequenceCancel",page);
        actions->addWidget(save);
        actions->addWidget(cancel);
        actions->addStretch();
        layout->addLayout(actions);
        connect(save,&QPushButton::clicked,this,[this]{ saveSequence(); });
        connect(cancel,&QPushButton::clicked,this,[this]{ select(1); });
        pages->addWidget(page);
    }

    void saveSequence()
    {
        QJsonObject changed;
        const auto update = [&changed](const char *key, bool value, bool previous) {
            if (value != previous) changed.insert(key,value);
        };
        update("holdTx",hold->isChecked(),initial.holdTx);
        update("autoSequence",automatic->isChecked(),initial.autoSequence);
        update("callFirst",first->isChecked(),initial.callFirst);
        update("useRr73",rr73->isChecked(),initial.useRr73);
        update("cqEven",cqEven->isChecked(),initial.cqEven);
        if (maxAttempts->value()!=initial.maxAttempts) changed.insert("maxAttempts",maxAttempts->value());
        QString error;
        if (!Ft8PracticeSettings::merge("sequencing",changed,error)) {
            sequenceStatus->setText(error);
            return;
        }
        select(1);
        sequenceStatus->setText("TX sequencing saved");
        if (onSaved) onSaved();
    }

    void buildCalibration()
    {
        auto *page = new QWidget(pages);
        auto *layout = new QVBoxLayout(page);
        layout->setContentsMargins(0,0,0,0);
        layout->setSpacing(16);
        auto *types=new QHBoxLayout;
        measurementChoice=button("K4 TEST measurement","k4SetupMeasureChoice",page);
        simulationChoice=button("Practice simulation","k4SetupSimulateChoice",page);
        for (auto *key : {measurementChoice,simulationChoice}) {
            key->setCheckable(true);
            types->addWidget(key);
        }
        types->addStretch(); layout->addLayout(types);
        connect(measurementChoice,&QPushButton::clicked,this,[this]{ setCalibrationType(true); updateCalibration(); });
        connect(simulationChoice,&QPushButton::clicked,this,[this]{ setCalibrationType(false); updateCalibration(); });
        bandLabel = text("","k4SetupCalibrationBand",page);
        layout->addWidget(bandLabel);
        calibrationStatus = text("","k4SetupCalibrationStatus",page);
        calibrationStatus->setWordWrap(true);
        layout->addWidget(calibrationStatus);
        explanation = text("Practice uses a simulated ALC meter and drive level. The K4 stays in receive.","",page);
        explanation->setWordWrap(true);
        layout->addWidget(explanation);
        meter = new QProgressBar(page);
        meter->setObjectName("k4SetupPracticeAlc");
        meter->setRange(0,10);
        meter->setValue(0);
        meter->setFormat("Simulated ALC  %v");
        layout->addWidget(meter);
        auto *actions = new QHBoxLayout;
        calibrate = button("Calibrate","k4SetupCalibrate",page);
        calibrate->setMinimumWidth(155);
        stop = button("Stop","k4SetupCalibrationStop",page);
        actions->addWidget(calibrate);
        actions->addWidget(stop);
        actions->addStretch();
        layout->addLayout(actions);
        layout->addStretch();
        connect(calibrate,&QPushButton::clicked,this,[this]{
            if (useTest) { if (startMeasurement) startMeasurement(); return; }
            runningBand = Ft8PracticeSettings::bandForHz(dialHz());
            if (runningBand.isEmpty()) return;
            calibrationTime.start();
            calibrationNotice.clear();
            updateCalibration();
        });
        connect(stop,&QPushButton::clicked,this,[this]{
            if (useTest) { if (stopMeasurement) stopMeasurement(); return; }
            runningBand.clear();
            calibrationNotice = "Practice calibration stopped.";
            updateCalibration();
        });
        pages->addWidget(page);
    }

    void setCalibrationType(bool real)
    {
        if (liveMeasuring && !real) return;
        useTest=real || live;
        if (useTest) runningBand.clear();
        measurementChoice->setVisible(!live); simulationChoice->setVisible(!live);
        measurementChoice->setChecked(useTest); simulationChoice->setChecked(!useTest);
        if (pages->currentIndex()==2) modeLabel->setText(useTest ? "K4 TEST" : "PRACTICE");
        explanation->setText(useTest ?
            "The K4 keys in TEST to measure TX audio. An external amplifier relay may switch. The measured level is saved for this band." :
            "Practice uses a simulated ALC meter and drive level. The K4 stays in receive.");
        meter->setFormat(useTest ? "Measured ALC  %v" : "Simulated ALC  %v");
    }

    void updateCalibration()
    {
        const qint64 hz = dialHz();
        const QString band = Ft8PracticeSettings::bandForHz(hz);
        if (band != shownBand) {
            shownBand = band;
            calibrationNotice.clear();
            if (!runningBand.isEmpty()) {
                runningBand.clear();
                calibrationNotice = "Band changed. Practice calibration stopped.";
            }
        }
        bandLabel->setText(hz<=0 ? "Waiting for K4 dial frequency…" :
            QString("%1 MHz   ·   %2").arg(double(hz)/1e6,0,'f',6).arg(
                band.isEmpty() ? QString("Outside supported bands") : band));
        if (useTest) {
            const bool known=backendAvailable && !band.isEmpty() && band==liveBand &&
                             liveState!=Ft8CalibrationState::Unknown;
            QString summary;
            if (!backendAvailable) summary="Waiting for the live TX service…";
            else if (band.isEmpty()) summary="Waiting for a supported K4 frequency…";
            else if (!known) summary="Checking "+band+" calibration for the current TX audio settings…";
            else if (liveState==Ft8CalibrationState::Measured) summary=band+" measured calibration saved.";
            else if (liveState==Ft8CalibrationState::Mismatch) summary=band+" TX audio settings have changed. Recalibrate.";
            else summary=band+" needs a measured calibration.";
            if (liveMeasuring) summary="Measurement in progress. Press Stop to cancel.";
            if (!liveText.isEmpty()) summary+="\n"+liveText;
            calibrationStatus->setText(summary);
            calibrate->setText(known && liveState==Ft8CalibrationState::Measured ? "Recalibrate in K4 TEST" : "Calibrate in K4 TEST");
            calibrate->setMinimumWidth(248);
            calibrate->setEnabled(known && !liveMeasuring);
            meter->setValue(qBound(0,liveAlc,10));
            stop->setEnabled(liveMeasuring);
            return;
        }
        if (!runningBand.isEmpty()) {
            const int stage = qMin(3, int(calibrationTime.elapsed()/600));
            const int gainDb = -30 + 3 * stage;
            meter->setValue(qMin(4,stage+1));
            calibrate->setEnabled(false);
            stop->setEnabled(true);
            calibrationStatus->setText(QString("Simulating %1 calibration   ·   %2 dB").arg(band).arg(gainDb));
            if (stage < 3) return;
            const QJsonObject record{{"kind","simulated"},{"model",1},{"driveDb",gainDb},
                {"utc",QDateTime::currentDateTimeUtc().toString(Qt::ISODateWithMs)}};
            QString error;
            const bool saved = Ft8PracticeSettings::merge("practiceCalibrations",QJsonObject{{band,record}},error);
            runningBand.clear();
            calibrationNotice = error;
            if (saved && onSaved) onSaved();
        }
        // Read back even when idle: another display may calibrate this band.
        QString error;
        auto current = Ft8PracticeSettings::load(&error);
        const bool stored = current.calibrated(band);
        QString message;
        if (stored) {
            const auto record = current.practiceCalibrations.value(band).toObject();
            const auto when = QDateTime::fromString(record.value("utc").toString(),Qt::ISODate);
            message = QString("%1 practice calibration saved   ·   %2 dB   ·   %3 UTC")
                .arg(band).arg(record.value("driveDb").toDouble(),0,'f',1)
                .arg(when.toUTC().toString("yyyy-MM-dd HH:mm:ss"));
        } else if (!band.isEmpty()) {
            message = band + " needs a practice calibration.";
        } else {
            message = "Tune the K4 to an amateur band to practice calibration.";
        }
        if (!calibrationNotice.isEmpty()) message = calibrationNotice + "\n" + message;
        calibrationStatus->setText(error.isEmpty() ? message : error);
        meter->setValue(stored ? 4 : 0);
        calibrate->setText(stored ? "Repeat simulation" : "Simulate");
        calibrate->setEnabled(!band.isEmpty() && error.isEmpty());
        stop->setEnabled(false);
    }

    std::function<qint64()> dialHz;
    std::function<void()> closeSetup;
    Ft8PracticeSettings initial;
    QStackedWidget *pages;
    Ft8UpdatePage *updater;
    Ft8StockPage *stock;
    QButtonGroup *group;
    QLineEdit *callEdit, *gridEdit, *activeInput = nullptr;
    QLabel *preview = nullptr, *stationStatus, *sequenceStatus, *bandLabel, *calibrationStatus;
    QCheckBox *hold, *automatic, *first, *rr73;
    QPushButton *cqEven, *cqOdd;
    QSpinBox *maxAttempts;
    QPushButton *calibrate, *stop, *back, *measurementChoice, *simulationChoice;
    QProgressBar *meter;
    QLabel *modeLabel,*explanation;
    bool live=false,useTest=true,backendAvailable=false,liveMeasuring=false;
    Ft8CalibrationState liveState=Ft8CalibrationState::Unknown;
    QString liveBand,liveText;
    int liveAlc=0;
    QTimer calibrationTick;
    QElapsedTimer calibrationTime;
    QString runningBand, shownBand, calibrationNotice;
};
