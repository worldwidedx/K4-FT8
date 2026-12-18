#pragma once

#include <QtCore/QDateTime>
#include <QtCore/QFile>
#include <QtCore/QFileInfo>
#include <QtCore/QLockFile>
#include <QtCore/QJsonArray>
#include <QtCore/QJsonDocument>
#include <QtCore/QJsonObject>
#include <QtCore/QPersistentModelIndex>
#include <QtCore/QRegularExpression>
#include <QtCore/QSignalBlocker>
#include <QtCore/QTimer>
#include <QtGui/QHideEvent>
#include <QtGui/QMouseEvent>
#include <QtGui/QPainter>
#include <QtGui/QShowEvent>
#include <QtNetwork/QLocalSocket>
#include <QtWidgets/QHeaderView>
#include <QtWidgets/QLabel>
#include <QtWidgets/QPushButton>
#include <QtWidgets/QStyle>
#include <QtWidgets/QStyledItemDelegate>
#include <QtWidgets/QTableWidget>
#include <QtWidgets/QVBoxLayout>
#include <functional>
#include <memory>
#include "bandselector.h"
#include "logbookclient.h"
#include "lookupupdate.h"
#include "practicesetup.h"
#include "practiceexchange.h"
#include "liveexchange.h"

namespace {
constexpr int touchHoldMs = 500;
constexpr int touchSlopPx = 12;

bool cancelsPress(QEvent::Type type)
{
    return type == QEvent::Hide || type == QEvent::Leave || type == QEvent::UngrabMouse ||
           type == QEvent::TouchCancel || type == QEvent::WindowDeactivate || type == QEvent::EnabledChange;
}

class AudioWaterfall final : public QWidget
{
public:
    explicit AudioWaterfall(QWidget *parent) : QWidget(parent)
    {
        setObjectName("k4Ft8Waterfall");
        setFixedHeight(historyRows + axisHeight);
        hold.setSingleShot(true);
        hold.setTimerType(Qt::PreciseTimer);
        hold.setInterval(touchHoldMs);
        connect(&hold, &QTimer::timeout, this, [this] {
            if (isVisible() && isEnabled() && onTxPreview) onTxPreview(pressHz);
        });
    }

    void addSpectrum(const QJsonObject &event)
    {
        const auto levels = event.value("levels").toArray();
        const int low = event.value("min_hz").toInt();
        const int high = event.value("max_hz").toInt();
        if (levels.size() < 2 || levels.size() > 2048 || low < 0 || high <= low) return;
        if (history.width() != levels.size() || low != lowHz || high != highHz) {
            cancelPress();
            history = QImage(levels.size(), historyRows / rowHeight, QImage::Format_RGB32);
            history.fill(QColor("#07131f"));
            head = 0;
            lowHz = low;
            highHz = high;
        }
        head = (head + history.height() - 1) % history.height();
        auto *pixels = reinterpret_cast<QRgb *>(history.scanLine(head));
        for (int i = 0; i < levels.size(); ++i) {
            const int v = qBound(0, levels.at(i).toInt(), 255);
            pixels[i] = qRgb(qMax(0, 3 * (v - 170)),
                             qBound(0, 2 * (v - 50), 240),
                             qBound(24, 2 * v - qMax(0, 4 * (v - 155)), 220));
        }
        show();
        update();
    }

    void clear()
    {
        cancelPress();
        history = QImage();
        rxHz = txPreviewHz = -1;
        hide();
    }
    void cancelPress() { hold.stop(); }
    void selectRx(int hz) { rxHz = hz; update(); }
    void selectTx(int hz) { txPreviewHz = hz; update(); }
    void setFt4(bool value)
    {
        if (rowHeight!=(value ? 2 : 1)) clear();
        rowHeight=value ? 2 : 1;
    }

    std::function<void(int)> onRx;
    std::function<void(int)> onTxPreview;

protected:
    bool event(QEvent *event) override
    {
        if (cancelsPress(event->type())) cancelPress();
        return QWidget::event(event);
    }

    void mousePressEvent(QMouseEvent *event) override
    {
        cancelPress();
        if (history.isNull()) return;
        const int hz = lowHz + qRound(qBound(0, event->x(), width()-1) *
                                      double(highHz-lowHz) / qMax(1, width()-1));
        // KUI also delivers touchscreen presses as left clicks. Defer RX so
        // a hold leaves the followed station untouched, even before timeout.
        if (event->button() == Qt::LeftButton) {
            pressPos = event->pos();
            pressHz = hz;
            hold.start();
        } else if (event->button() == Qt::RightButton && onTxPreview) {
            onTxPreview(hz);
        }
        event->accept();
    }

    void mouseMoveEvent(QMouseEvent *event) override
    {
        if (hold.isActive() && !nearPress(event->pos())) cancelPress();
        event->accept();
    }

    void mouseReleaseEvent(QMouseEvent *event) override
    {
        // A fired or cancelled single-shot timer consumes the release.
        if (event->button() == Qt::LeftButton && hold.isActive()) {
            cancelPress();
            if (nearPress(event->pos()) && onRx) onRx(pressHz);
        }
        event->accept();
    }

    void paintEvent(QPaintEvent *) override
    {
        QPainter p(this);
        p.fillRect(rect(), QColor("#07131f"));
        if (history.isNull()) return;
        const int h = historyRows;
        const int first = history.height()-head;
        p.drawImage(QRect(0,0,width(),first*rowHeight), history, QRect(0,head,history.width(),first));
        if (head) p.drawImage(QRect(0,first*rowHeight,width(),head*rowHeight), history, QRect(0,0,history.width(),head));
        const auto xAt = [this](int hz) { return qRound((width()-1)*double(hz-lowHz)/(highHz-lowHz)); };
        p.setPen(QColor("#b5c9d5"));
        QFont font = p.font();
        font.setPixelSize(14);
        p.setFont(font);
        for (int hz = ((lowHz+499)/500)*500; hz <= highHz; hz += 500)
            p.drawText(QRect(xAt(hz)-24,h,48,height()-h), Qt::AlignCenter, QString::number(hz));
        const auto marker = [&](int hz, QColor color, const QString &name) {
            if (hz < lowHz || hz > highHz) return;
            const int x = xAt(hz);
            p.setPen(QPen(color,2));
            p.drawLine(x,0,x,h-1);
            const QRect label(qBound(0,x+1,qMax(0,width()-34)),0,34,20);
            p.fillRect(label,color);
            p.setPen(Qt::black);
            p.drawText(label,Qt::AlignCenter,name);
        };
        marker(rxHz,QColor("#68dfab"),"RX");
        marker(txPreviewHz,QColor("#ff9c73"),"TX");
    }

private:
    bool nearPress(const QPoint &pos) const
    {
        return rect().contains(pos) && (pos - pressPos).manhattanLength() <= touchSlopPx;
    }
    QTimer hold;
    QPoint pressPos;
    int pressHz = 0;

    // Two periods, one spectrum every 200 ms. FT4 scrolls twice as fast.
    int rowHeight=1;
    static constexpr int historyRows = 2 * 15 * 5;
    static constexpr int axisHeight = 24;
    QImage history;
    int lowHz = 100, highHz = 3300, head = 0, rxHz = -1, txPreviewHz = -1;
};

QString sendingCall(const QJsonObject &event)
{
    if (event.contains("station")) return event.value("station").toString();
    if (!event.value("call").toString().isEmpty()) return event.value("call").toString();
    const auto words = event.value("message").toString().simplified().split(' ', Qt::SkipEmptyParts);
    if (words.size() < 2) return {};
    const bool cq = words.first() == "CQ";
    static const QRegularExpression call("^(?:[A-Z0-9]+/)?[A-Z0-9]*[0-9][A-Z]+(?:/[A-Z0-9]+)?$");
    // Directed standard messages put the sender second; CQ may include a region.
    const int limit = cq ? qMin(3, words.size()) : 2;
    for (int i=1; i<limit; ++i) {
        QString token = words.at(i);
        if (token.startsWith('<') && token.endsWith('>')) token = token.mid(1,token.size()-2);
        if (call.match(token).hasMatch()) return token;
    }
    return {};
}

// Only match the destination field. Resolved hashed calls are displayed in
// angle brackets. Free text, the sender, and calls with a similar prefix
// must not be mistaken for a reply to this station.
bool addressedTo(const QString &message,const QString &sender,const QString &myCall)
{
    if (myCall.isEmpty() || sender==myCall) return false;
    const auto text=message.simplified();
    auto recipient=text.section(' ',0,0);
    if (recipient.startsWith('<') && recipient.endsWith('>'))
        recipient=recipient.mid(1,recipient.size()-2);
    if (recipient!=myCall) return false;
    // The decoder also leaves the sender empty for an unresolved hash.
    return !sender.isEmpty() || text.section(' ',1,1)=="<...>";
}

// Keep CQ colors and directed replies legible even when a row is selected.
class DecodeDelegate final : public QStyledItemDelegate
{
public:
    explicit DecodeDelegate(QTableWidget *table) : QStyledItemDelegate(table),table(table) {}
    bool split=false;

    void paint(QPainter *painter,const QStyleOptionViewItem &option,const QModelIndex &index) const override
    {
        const auto reply=index.data(Qt::BackgroundRole);
        const bool selected=option.state & QStyle::State_Selected;
        if (reply.isValid()) {
            // A selected caller stays yellow. An outline distinguishes it
            // from any other callers that answered in the same period.
            const auto rect=option.rect;
            painter->fillRect(rect,reply.value<QBrush>());
            const QColor edge(selected ? "#a55c00" : "#e6cd23");
            painter->fillRect(rect.left(),rect.bottom()-(selected ? 1 : 0),rect.width(),selected ? 2 : 1,edge);
            if (selected) {
                painter->fillRect(rect.left(),rect.top(),rect.width(),2,edge);
                if (index.column()==0 || index.column()==5)
                    painter->fillRect(index.column()==0 ? rect.left() : rect.right()-1,rect.top(),2,rect.height(),edge);
            }
            if (!split || index.column()<4) {
                const bool numeric=index.column()<4;
                const int pad=numeric ? 1 : 5;
                const auto box=rect.adjusted(pad,0,-pad,0);
                const auto text=index.data().toString();
                const auto font=index.data(Qt::FontRole).value<QFont>();
                const int width=QFontMetrics(font,table).horizontalAdvance(text);
                painter->save();
                painter->setClipRect(rect,Qt::IntersectClip);
                painter->setFont(font);
                painter->setPen(Qt::black);
                painter->translate(box.topLeft());
                if (width>box.width()) painter->scale(qreal(box.width())/width,1);
                painter->drawText(QRect(0,0,qMax(width,box.width()),box.height()),
                                  (numeric ? Qt::AlignHCenter : Qt::AlignLeft)|Qt::AlignVCenter|Qt::TextSingleLine,text);
                painter->restore();
                return;
            }
        } else if (!split || index.column()<4) {
            QStyledItemDelegate::paint(painter,option,index);
            return;
        } else {
            QStyleOptionViewItem background(option);
            initStyleOption(&background,index);
            background.text.clear();
            table->style()->drawControl(QStyle::CE_ItemViewItem,&background,painter,table);
        }
        // Keep both real table cells for selection, hover, and mouse actions.
        // Paint their shared text layout clipped to each cell. A long decode
        // can cross the divider without moving the headers or any other row.
        const auto msg=index.sibling(index.row(),4);
        const auto loc=index.sibling(index.row(),5);
        const QRect left=table->visualRect(msg),right=table->visualRect(loc);
        const QRect line=left.united(right).adjusted(5,0,-5,0);
        if (line.width()<=0) return;
        const auto message=msg.data().toString();
        const QFont messageFont=qvariant_cast<QFont>(msg.data(Qt::FontRole));
        const int width=QFontMetrics(messageFont,table).horizontalAdvance(message);
        const int locationX=qMax(right.left()+5,line.left()+width+10);
        const auto locationFont=reply.isValid() ? messageFont : table->font();
        const auto location=fitLocation(loc,line.right()+1-locationX,QFontMetrics(locationFont,table));
        const auto color=[&](const QModelIndex &cell) {
            const auto brush=cell.data(Qt::ForegroundRole);
            return brush.isValid() ? brush.value<QBrush>().color() :
                option.palette.color(selected ? QPalette::HighlightedText : QPalette::Text);
        };
        painter->save();
        painter->setClipRect(option.rect,Qt::IntersectClip);
        painter->setFont(messageFont);
        painter->setPen(color(msg));
        const int flags=Qt::AlignLeft|Qt::AlignVCenter|Qt::TextSingleLine;
        if (width>line.width()) {
            // A pair of extended calls can exceed even the two columns.
            // Keep the complete message and its 18px height in that case.
            painter->translate(line.topLeft());
            painter->scale(qreal(line.width())/width,1);
            painter->drawText(QRect(0,0,width,line.height()),flags,message);
        } else {
            painter->drawText(line,flags,message);
            if (!location.isEmpty()) {
                painter->setFont(locationFont);
                painter->setPen(color(loc));
                painter->drawText(QRect(locationX,line.top(),line.right()+1-locationX,line.height()),
                                  flags,location);
            }
        }
        painter->restore();
    }
protected:
    void initStyleOption(QStyleOptionViewItem *option,const QModelIndex &index) const override
    {
        QStyledItemDelegate::initStyleOption(option,index);
        const auto color=index.data(Qt::ForegroundRole);
        if (color.isValid()) option->palette.setBrush(QPalette::HighlightedText,color.value<QBrush>());
    }
private:
    QTableWidget *table;
    QString fitLocation(const QModelIndex &index,int space,const QFontMetrics &metrics) const
    {
        if (space<=0) return {};
        const auto fits=[&](const QString &s) { return !s.isEmpty() && metrics.horizontalAdvance(s)<=space; };
        const QString full=index.data().toString();
        const QString compact=index.data(Qt::UserRole+1).toString();
        if (full.isEmpty()) return {};
        const QString separator=QStringLiteral(" · ");
        // Some long entity names already arrive as a DXCC prefix. Prefer
        // a readable name from the details when it fits without the zone.
        if (full==compact && full.contains(separator)) {
            const auto country=index.data(Qt::ToolTipRole).toString().section('\n',0,0).section(separator,0,0);
            if (fits(country)) return country;
        }
        if (fits(full)) return full;
        const QString name=full.section(separator,0,0);
        if (fits(name)) return name;
        // A grid covering many states may have a USA/zone fallback.
        if (!full.contains(separator) && fits(compact)) return compact;
        const QString shortened=metrics.elidedText(name,Qt::ElideRight,space);
        if (shortened.size()>=5) return shortened;
        const auto prefix=compact.section(separator,0,0);
        return fits(prefix) ? prefix : QString();
    }
};

class DecodeTable final : public QTableWidget
{
public:
    explicit DecodeTable(QWidget *parent) : QTableWidget(0,6,parent)
    {
        hold.setSingleShot(true);
        hold.setTimerType(Qt::PreciseTimer);
        hold.setInterval(touchHoldMs);
        connect(&hold,&QTimer::timeout,this,[this] {
            // The table can scroll or prune old decodes during the hold.
            // Never activate a new station that moved under the finger.
            consumeRelease=true;
            if (isVisible() && isEnabled() && stillOnRow(origin) && onHold)
                onHold(pressedIndex.row());
        });
    }

    std::function<void(int)> onHold;
    void cancelPress()
    {
        if (!hold.isActive()) return;
        hold.stop();
        consumeRelease=true;
    }

protected:
    bool viewportEvent(QEvent *event) override
    {
        if (cancelsPress(event->type())) cancelPress();
        return QTableWidget::viewportEvent(event);
    }
    void scrollContentsBy(int dx,int dy) override
    {
        if (dy) cancelPress();
        QTableWidget::scrollContentsBy(dx,dy);
    }
    void mousePressEvent(QMouseEvent *event) override
    {
        cancelPress();
        if (event->button()==Qt::LeftButton) {
            consumeRelease=false;
            origin=event->pos();
            pressedIndex=indexAt(origin);
            if (pressedIndex.isValid()) hold.start();
        }
        QTableWidget::mousePressEvent(event);
    }
    void mouseMoveEvent(QMouseEvent *event) override
    {
        if (hold.isActive() && !stillOnRow(event->pos())) cancelPress();
        QTableWidget::mouseMoveEvent(event);
    }
    void mouseReleaseEvent(QMouseEvent *event) override
    {
        if (event->button()==Qt::LeftButton) {
            if (hold.isActive() && !stillOnRow(event->pos())) cancelPress();
            hold.stop();
            if (consumeRelease) {
                consumeRelease=false;
                // Qt still needs to finish the press. A trailing cellClicked
                // would switch the active exchange a second time.
                const QSignalBlocker block(this);
                QTableWidget::mouseReleaseEvent(event);
                return;
            }
        }
        QTableWidget::mouseReleaseEvent(event);
    }

private:
    bool stillOnRow(const QPoint &pos) const
    {
        return pressedIndex.isValid() && viewport()->rect().contains(pos) &&
               (pos-origin).manhattanLength()<=touchSlopPx && rowAt(pos.y())==pressedIndex.row();
    }
    QTimer hold;
    QPersistentModelIndex pressedIndex;
    QPoint origin;
    bool consumeRelease=false;
};

class ReceivePage final : public QWidget
{
public:
    ReceivePage(QWidget *window, QPushButton *back)
        : QWidget(window, Qt::Tool | Qt::FramelessWindowHint | Qt::NoDropShadowWindowHint)
    {
        setObjectName("k4Ft8Page");
        setAutoFillBackground(true);
        lookupUpdate=new Ft8LookupUpdate(this);
        setStyleSheet(
            "#k4Ft8Page {background:#090e14;}"
            "#k4Ft8Page QLabel {background:transparent; color:#e4edf3; border:0; font:18px sans-serif;}"
            "#k4Ft8Page QLabel#k4Ft8Dial, #k4Ft8Page QLabel#k4Ft8Clock {font:15px sans-serif;}"
            "#k4Ft8Page QLabel#k4Ft8Mode {font:bold 15px sans-serif; color:#77e4b4;}"
            "#k4Ft8Page QLabel#k4Ft8PracticeBadge {font:bold 16px sans-serif; color:#9bc8ef;}"
            "#k4Ft8Page QPushButton#k4Ft8TxEnable, #k4Ft8Page QPushButton#k4Ft8Cq"
            " {background:#25333f; border:1px solid #70899a; border-radius:4px; color:white; padding:5px 8px; font:bold 16px sans-serif;}"
            "#k4Ft8Page QPushButton#k4Ft8TxEnable:checked {background:#79491a; border-color:#f0b071;}"
            "#k4Ft8Page QLabel#k4Ft8Selected {font:bold 17px sans-serif; color:#83e5bb;}"
            "#k4Ft8Page QLabel#k4Ft8Status {font:16px sans-serif; color:#b5c9d5;}"
            "#k4Ft8Page QLabel#k4Ft8TxPreview {font:15px sans-serif; color:#ffb093;}"
            "#k4Ft8Page QTableWidget {background:#0b131d; alternate-background-color:#101c28;"
            " color:#e8eef1; gridline-color:#243242; border:1px solid #314352;"
            " selection-background-color:#235574; font:18px sans-serif;}"
            "#k4Ft8Page QHeaderView::section {background:#162431; color:#b9cbd5; padding:5px;"
            " border:0; border-bottom:1px solid #344756; font:bold 14px sans-serif;}"
            "#k4Ft8Page QTableWidget::item {padding:2px 8px;}"
            "#k4Ft8Page QTableWidget#k4Ft8Decodes::item {padding:2px;}"
            "#k4Ft8Page QScrollBar:vertical {width:19px;}");
        auto *layout = new QVBoxLayout(this);
        layout->setContentsMargins(10,16,10,16);
        layout->setSpacing(6);
        auto *top = new QHBoxLayout;
        top->setContentsMargins(6,0,6,0);
        top->setSpacing(5);
        top->addWidget(back);
        protocol=new Ft8BandSelector(this,true);
        top->addWidget(protocol);
        modeSwitch = new QPushButton(this);
        modeSwitch->setObjectName("k4Ft8ModeSwitch");
        modeSwitch->setMinimumHeight(43);
        modeSwitch->setStyleSheet("background:#1d313f;color:#c6dfef;border:1px solid #70899a;"
                                  "border-radius:4px;padding:4px 8px;font:bold 15px sans-serif;");
        top->addWidget(modeSwitch);
        txEnable = new QPushButton("TX Enable",this);
        txEnable->setObjectName("k4Ft8TxEnable");
        txEnable->setCheckable(true);
        txEnable->setMinimumHeight(43);
        top->addWidget(txEnable);
        cqEven=new QPushButton("Even",this);
        cqOdd=new QPushButton("Odd",this);
        cqEven->setObjectName("k4Ft8CqEven");
        cqOdd->setObjectName("k4Ft8CqOdd");
        for (auto *key : {cqEven,cqOdd}) {
            key->setCheckable(true);
            key->setFixedSize(60,43);
            key->setStyleSheet("QPushButton {background:#162431;color:#b5c9d5;border:1px solid #536b7b;"
                               "border-radius:4px;font:bold 16px sans-serif;}"
                               "QPushButton:checked {background:#235574;color:white;border-color:#8ed6ff;}");
            connect(key,&QPushButton::clicked,this,[this,key] { chooseCqPeriod(key==cqEven); });
            top->addWidget(key);
        }
        cq = new QPushButton("CQ",this);
        cq->setObjectName("k4Ft8Cq");
        cq->setMinimumHeight(43);
        cq->setMinimumWidth(56);
        top->addWidget(cq);
        top->addStretch();
        bands=new Ft8BandSelector(this);
        top->addWidget(bands);
        auto *readouts=new QVBoxLayout;
        readouts->setSpacing(0);
        mode = label("Receive Only","k4Ft8Mode");
        dial = label("","k4Ft8Dial");
        clock = label("","k4Ft8Clock");
        mode->setAlignment(Qt::AlignRight|Qt::AlignVCenter);
        dial->setAlignment(Qt::AlignRight|Qt::AlignVCenter);
        clock->setAlignment(Qt::AlignRight|Qt::AlignVCenter);
        readouts->addWidget(mode);
        readouts->addWidget(dial);
        readouts->addWidget(clock);
        top->addLayout(readouts);
        auto *setupKey = new QPushButton("SETUP",this);
        setupKey->setObjectName("k4Ft8Setup");
        setupKey->setFixedSize(back->size());
        setupKey->setStyleSheet("QPushButton {font:bold 17px sans-serif;color:#ffc400;background:#1a2938;"
                                "border:1px solid #3a5368;border-radius:5px;padding:5px 9px;}"
                                "QPushButton:pressed {background:#315b73;}");
        top->addWidget(setupKey);
        layout->addLayout(top);
        auto *info = new QHBoxLayout;
        status = label("Connecting to receiver…","k4Ft8Status");
        status->setSizePolicy(QSizePolicy::Ignored,QSizePolicy::Preferred);
        slot = label("","k4Ft8Slot");
        info->addWidget(status,1);
        setupAction=new QPushButton(this);
        setupAction->setObjectName("k4Ft8SetupAction");
        setupAction->setStyleSheet("background:#25333f;color:white;border:1px solid #70899a;"
                                   "border-radius:3px;padding:3px 8px;font:bold 15px sans-serif;");
        setupAction->hide();
        info->addWidget(setupAction);
        cqNext=label("","k4Ft8CqNext");
        cqNext->setStyleSheet("color:#9bc8ef;font:16px sans-serif;padding-right:12px;");
        info->addWidget(cqNext);
        info->addWidget(slot);
        layout->addLayout(info);

        waterfall = new AudioWaterfall(this);
        waterfall->hide();
        layout->addWidget(waterfall);
        table = new DecodeTable(this);
        table->setObjectName("k4Ft8Decodes");
        decodeDelegate=new DecodeDelegate(table);
        table->setItemDelegate(decodeDelegate);
        table->setHorizontalHeaderLabels({"UTC","dB","DT (s)","Audio Hz","Message","Location"});
        for (int i=0; i<4; ++i) table->horizontalHeaderItem(i)->setTextAlignment(Qt::AlignCenter);
        table->horizontalHeaderItem(1)->setToolTip("Signal-to-noise ratio (dB)");
        table->horizontalHeaderItem(2)->setToolTip("Time difference (seconds)");
        table->horizontalHeaderItem(3)->setToolTip("Audio frequency (Hz)");
        table->setSelectionBehavior(QAbstractItemView::SelectRows);
        table->setSelectionMode(QAbstractItemView::SingleSelection);
        table->setEditTriggers(QAbstractItemView::NoEditTriggers);
        table->setAlternatingRowColors(true);
        table->setWordWrap(false);
        table->setShowGrid(false);
        table->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
        table->verticalHeader()->hide();
        table->verticalHeader()->setDefaultSectionSize(34);
        table->horizontalHeader()->setSectionResizeMode(QHeaderView::Fixed);
        table->horizontalHeader()->setSectionResizeMode(4,QHeaderView::Stretch);
        table->horizontalHeader()->setDefaultAlignment(Qt::AlignLeft | Qt::AlignVCenter);
        setDecodeColumns(false);
        auto *panes=new QHBoxLayout;
        panes->setSpacing(8);
        panes->addWidget(table,61);
        liveExchange=new LiveExchange(this);
        panes->addWidget(liveExchange,39);
        exchange=new Ft8PracticeExchange(this);
        panes->addWidget(exchange,39);
        exchange->onPanelVisible=liveExchange->onPanelVisible=[this](bool visible) { setDecodeColumns(visible); };
        layout->addLayout(panes,1);
        auto *footer = new QHBoxLayout;
        selected = label(stationHint(),"k4Ft8Selected");
        selected->setSizePolicy(QSizePolicy::Ignored,QSizePolicy::Preferred);
        preview = label("","k4Ft8TxPreview");
        footer->addWidget(selected,1);
        receipt=label("","k4Ft8Receipt");
        receipt->hide();
        footer->addWidget(receipt);
        receiptTimer.setSingleShot(true);
        connect(&receiptTimer,&QTimer::timeout,receipt,&QWidget::hide);
        footer->addWidget(preview);
        layout->addLayout(footer);

        setup = new Ft8PracticeSetup(this,[this] { return dialHz; },[this,setupKey] {
            setupKey->setFocus(Qt::OtherFocusReason);
            refreshBandSelector();
            if (live) { clearEnableHint(); requestLiveStatus(); }
        },back->width());
        setup->hide();
        connect(setupKey,&QPushButton::clicked,this,[this] {
            if (tuning()) endTune();
            haltLive("Opened FT8/FT4 Setup");
            disarmPractice();
            setup->openMenu();
        });
        connect(setupAction,&QPushButton::clicked,this,[this] {
            if (!live || busyLive()) return;
            if (setupAction->text()=="Station Setup") setup->openStation();
            else setup->openCalibration();
        });
        exchange->onSequenceChanged = liveExchange->onSequenceChanged = [this] { updateSequenceControls(); };
        liveExchange->disarm = [this](const QString &reason) { haltLive(reason); };
        liveExchange->haltExchange = [this](const QString &reason) { cancelExchange({},reason); };
        liveExchange->completed = [this](QJsonObject contact) {
            if (!live || !liveArmed || cancelingExchange || !exchangeId) return;
            const auto call=contact.value("call").toString();
            const int hz=contact.take("tx_hz").toInt();
            contact.insert("frequency_hz",double(dialHz+hz));
            contact.insert("band",Ft8PracticeSettings::bandForHz(dialHz));
            Ft8LogbookClient::request(this,{{"op","save"},{"contact",contact}},[this,call](const QJsonObject &result) {
                const bool ok=result.value("ok").toBool();
                receipt->setStyleSheet(ok ? "color:#83e5bb;" : "color:#ffab82;");
                receipt->setText(call+(ok ? " logged" : " · save unconfirmed · check Logbook"));
                receipt->setToolTip(result.value("text").toString());
                receipt->show();
                receiptTimer.start(ok ? 6000 : 30000);
            });
        };
        liveExchange->send = [this](QJsonObject command) {
            if (!exchangeId) exchangeId=++nextExchangeId;
            command.insert("exchange_id",double(exchangeId));
            sendLive(command);
        };
        setup->startMeasurement = [this] {
            if (tuning() || busyLive() || !dialHz || !txConnected()) return;
            operationId=++nextOperationId;
            measuring=true;
            operationBand=Ft8PracticeSettings::bandForHz(dialHz);
            stopReason.clear();
            liveText="Requesting K4 TEST calibration…";
            updateLiveSetup();
            sendLive(QJsonObject{{"op","calibrate"}});
        };
        setup->stopMeasurement = [this] { haltLive("Operator stopped calibration"); };
        setup->onSaved = [this] {
            if (measuring) haltLive("Station settings changed during calibration");
            else checkEnabledSettings();
            refreshCqPeriod();
        };
        connect(modeSwitch,&QPushButton::clicked,this,[this] {
            if (busyLive()) { notice("Disable live TX before switching modes"); return; }
            disarmPractice(); liveExchange->close();
            setLiveMode(!live);
        });
        setLiveMode(!qEnvironmentVariableIsSet("K4_FT8_START_IN_PRACTICE"));
        connect(protocol,static_cast<void(QComboBox::*)(int)>(&QComboBox::activated),this,[this](int index) {
            const QString requested=protocol->itemData(index).toString();
            protocol->setCurrentIndex(ft4 ? 1 : 0);
            if (requested==digitalMode() || !protocol->isEnabled()) return;
            const auto channels=menus.value(requested).toArray();
            const auto current=Ft8PracticeSettings::bandForHz(dialHz);
            for (const auto &item : channels) {
                const auto channel=item.toObject();
                if (channel.value("band").toString()==current) {
                    beginTune(current,channel.value("hz").toInt(),requested);
                    return;
                }
            }
            // There is no standard FT4 160 m channel. Show the alternatives
            // without changing the dial or mode until a band is chosen.
            if (channels.isEmpty()) { notice("Waiting for the band list"); return; }
            pendingProtocol=requested;
            bands->setChannels(channels);
            bands->setCurrentIndex(-1);
            notice("Choose a "+requested+" band");
            QTimer::singleShot(0,this,[this] {
                if (isVisible() && !pendingProtocol.isEmpty()) bands->showPopup();
            });
        });
        bands->dismissed=[this] {
            if (pendingProtocol.isEmpty()) return;
            QTimer::singleShot(0,this,[this] {
                if (pendingProtocol.isEmpty()) return;
                pendingProtocol.clear();
                bands->setChannels(menus.value(digitalMode()).toArray());
                refreshBandSelector();
            });
        };
        connect(bands,static_cast<void(QComboBox::*)(int)>(&QComboBox::activated),this,[this](int index) {
            const QString target=bands->itemData(index).toString();
            const auto hz=bands->itemData(index,Qt::UserRole+1).toLongLong();
            const auto requested=pendingProtocol.isEmpty() ? digitalMode() : pendingProtocol;
            refreshBandSelector(); // Only a confirmed receiver update can move the band indicator.
            if (!target.isEmpty() && hz>0 && bands->isEnabled() &&
                (hz!=dialHz || requested!=digitalMode() || (!liveArmed && !practiceLock)))
                beginTune(target,hz,requested);
        });
        tuneTimer.setSingleShot(true);
        connect(&tuneTimer,&QTimer::timeout,this,[this] {
            endTune("K4 tuning not confirmed. Check the dial.");
        });
        connect(&txSocket,&QLocalSocket::readyRead,this,[this] { receiveTx(); });
        connect(&txSocket,&QLocalSocket::connected,this,[this] {
            dispatchTune();
            refreshBandSelector();
            requestLiveStatus();
        });
        connect(&txSocket,&QLocalSocket::disconnected,this,[this] {
            if (tuning()) endTune("K4 tuning interrupted. Check the dial.");
            liveStopLocally("Live TX service disconnected");
            forgetMeasurement(); txPending.clear(); updateLiveSetup();
        });
        exchange->onDisable = [this] { disarmPractice(); };
        connect(txEnable,&QPushButton::toggled,this,[this] { refreshBandSelector(); });
        connect(txEnable,&QPushButton::clicked,this,[this](bool wanted) {
            if (tuning()) {
                // Let the dial change finish, but never re-arm after Cancel TX.
                txEnable->setChecked(false);
                tune.restore=RestoreTx::Off;
                if (tune.step==TuneStep::Calibration) endTune();
                else updateTuneControls();
                notice("TX will stay off");
                return;
            }
            if (live) {
                txEnable->setChecked(liveArmed);
                if (liveArmed || arming) {
                    haltLive("Operator disabled TX");
                    liveExchange->close();
                } else enableLive(true);
                return;
            }
            if (wanted) {
                const bool reply=exchange->hasReplyPreview();
                enablePractice();
                if (reply && practiceLock) exchange->startPreview();
            }
            else disarmPractice();
        });
        connect(cq,&QPushButton::clicked,this,[this] {
            if (reopenExchange()) return;
            checkEnabledSettings();
            const auto options=Ft8PracticeSettings::load();
            if (options.cqEven!=cqEven->isChecked()) {
                refreshCqPeriod(); notice("CQ period changed on other display · check and tap CQ again"); return;
            }
            if (live) { liveExchange->openExchange({},true,txAudioHz,options,liveArmed); return; }
            exchange->openCq(txAudioHz,options,bool(practiceLock));
        });
        connect(table,&QTableWidget::cellClicked,this,[this](int row,int) { chooseStation(row,false); });
        connect(table,&QTableWidget::cellDoubleClicked,this,[this](int row,int) { chooseStation(row,true); });
        table->onHold=[this](int row) { chooseStation(row,true); };
        waterfall->onRx = [this](int hz) {
            table->clearSelection();
            follow({});
            selectedLocation=QModelIndex();
            selected->setText(QString("RX   %1 Hz").arg(hz));
            waterfall->selectRx(hz);
        };
        waterfall->onTxPreview = [this](int hz) {
            // An explicit TX marker move is independent of station selection
            // and the Hold TX preference, including with the panel hidden.
            selectTx(qBound(100,hz,3200));
            if (live) {
                if (!cancelingExchange && (liveExchange->engaged() || liveExchange->isVisible()))
                    liveExchange->setTransmitHz(txAudioHz);
            } else if (exchange->isRunning() || exchange->isVisible()) {
                exchange->setTransmitHz(txAudioHz);
            }
        };
        connect(&socket,&QLocalSocket::readyRead,this,[this] { receive(); });
        connect(&socket,&QLocalSocket::connected,this,[this] {
            if (enableHint.isEmpty()) status->setText("Waiting for receiver audio…");
        });
        connect(&socket,&QLocalSocket::disconnected,this,[this] {
            table->cancelPress();
            if (tuning()) endTune();
            haltLive("Receiver disconnected");
            liveExchange->close();
            disarmPractice();
            dialHz = 0;
            dial->clear();
            refreshBandSelector();
            if (isVisible()) status->setText("Receiver disconnected · reconnecting…");
            pending.clear();
        });
        connect(&tick,&QTimer::timeout,this,[this] { refresh(); });
        connect(&slotTick,&QTimer::timeout,this,[this] { updateSlotClock(); });
    }

    ~ReceivePage() override
    {
        // Closing a still-connected QLocalSocket emits disconnected(). Its
        // handlers use UI and state members which are destroyed before it.
        disconnect(&socket,nullptr,this,nullptr);
        disconnect(&txSocket,nullptr,this,nullptr);
        socket.abort();
        txSocket.abort();
    }

    void openReceiverFromFn()
    {
        // Only opening the receiver from Fn tunes. Setup, receiver resets,
        // socket reconnects and ordinary show events are passive.
        beginTune("auto",0,"auto");
    }

protected:
    void showEvent(QShowEvent *event) override
    {
        QWidget::showEvent(event);
        reset();
        status->setText("Connecting to receiver…");
        tick.start(1000);
        slotTick.start(250);
        refresh();
        lookupUpdate->start();
    }

    void hideEvent(QHideEvent *event) override
    {
        protocol->hidePopup();
        bands->hidePopup();
        if (tuning()) endTune();
        lookupUpdate->stop();
        haltLive("Left FT8/FT4");
        liveExchange->close();
        setup->hide();
        disarmPractice();
        tick.stop();
        slotTick.stop();
        socket.abort();
        txSocket.abort();
        pending.clear();
        QWidget::hideEvent(event);
    }

private:
    enum class TuneStep { Idle, Stopping, Waiting, Requested, Readback, Calibration };
    enum class RestoreTx { Off, Live, Practice };
    struct BandChange {
        TuneStep step=TuneStep::Idle;
        RestoreTx restore=RestoreTx::Off;
        QString band,mode;
        qint64 id=0,hz=0,stopId=0;
        QString identity;
    } tune;
    bool tuning() const { return tune.step!=TuneStep::Idle; }
    QString digitalMode() const { return Ft8Timing::mode(ft4); }
    void applyProtocol(bool useFt4)
    {
        if (useFt4==ft4) return;
        ft4=useFt4;
        pendingProtocol.clear();
        protocol->setCurrentIndex(ft4 ? 1 : 0);
        bands->setChannels(menus.value(digitalMode()).toArray());
        waterfall->setFt4(ft4);
        liveExchange->setFt4(ft4);
        exchange->setFt4(ft4);
        lastSlotCount=-1;
        updateSlotClock();
        refreshCqPeriod();
    }
    bool tuningAllowed() const
    {
        return isVisible() && !setup->isVisible() && !tuning() &&
               !arming && !measuring && !stopping && !cancelingExchange;
    }
    void refreshBandSelector()
    {
        const int index=bands->findData(Ft8PracticeSettings::bandForHz(dialHz));
        if (bands->currentIndex()!=index) bands->setCurrentIndex(index);
        bands->setEnabled(bands->count()>0 && txConnected() && tuningAllowed());
        protocol->setEnabled(!menus.isEmpty() && txConnected() && tuningAllowed());
    }
    void updateTuneControls()
    {
        const bool canCancel=tune.restore!=RestoreTx::Off;
        txEnable->setText(canCancel ? "Cancel TX" : "TX Enable");
        txEnable->setEnabled(canCancel || (!tuning() && !stopping));
        setupAction->setEnabled(!tuning());
        modeSwitch->setEnabled(!tuning());
        cq->setEnabled(!tuning());
        refreshBandSelector();
    }
    void beginTune(const QString &target,qint64 hz,const QString &requested)
    {
        if (!tuningAllowed()) return;
        // An automatic Fn opening never inherits transmit permission.
        if (target=="auto" && (liveArmed || practiceLock || sequenceRunning())) return;
        table->cancelPress();
        tune.id=++nextTuneId;
        tune.band=target;
        tune.mode=requested;
        tune.hz=hz;
        tune.step=TuneStep::Waiting;
        tuneTimer.start(10000);
        clearEnableHint();
        if (liveArmed || practiceLock) {
            tune.identity=identityAtEnable;
            tune.restore=liveArmed ? RestoreTx::Live : RestoreTx::Practice;
        }
        // End the old contact and release the controller before moving the
        // dial. A tune can restore TX Enable but never restart that contact.
        if (liveArmed) {
            tune.step=TuneStep::Stopping;
            tune.stopId=operationId;
            haltLive("K4 dial changed");
        } else if (practiceLock) {
            disarmPractice();
        }
        liveExchange->close();
        updateTuneControls();
        dispatchTune();
    }
    void dispatchTune()
    {
        if (tune.step!=TuneStep::Waiting || !txConnected()) return;
        tune.step=TuneStep::Requested; // Never replay a mutation after disconnect.
        sendLive({{"op","ft8_tune"},{"band",tune.band},{"mode",tune.mode},{"request_id",double(tune.id)}});
    }
    void tuneReply(const QJsonObject &event)
    {
        if (tune.step!=TuneStep::Requested || qint64(event.value("request_id").toDouble())!=tune.id) return;
        const auto actual=event.value("mode").toString("FT8");
        if (event.value("menus").isObject()) menus=event.value("menus").toObject();
        if (menus.isEmpty()) menus.insert("FT8",event.value("bands"));
        bands->setChannels(menus.value(digitalMode()).toArray());
        const qint64 hz=qint64(event.value("dial_hz").toDouble());
        if (!event.value("ok").toBool() || hz<=0) {
            const QString reason=event.value("text").toString();
            endTune(reason.isEmpty() ? QString("K4 tuning failed. Check the dial.") : reason);
            return;
        }
        if ((actual!="FT8" && actual!="FT4") || (tune.mode!="auto" && actual!=tune.mode) ||
            (tune.hz && (tune.hz!=hz || event.value("band").toString()!=tune.band))) {
            endTune("K4 confirmed a different channel. TX remains off.");
            return;
        }
        tune.mode=actual;
        // The CAT reply and receiver stream arrive on different sockets.
        // Wait for both, regardless of the order of their delivery.
        tune.hz=hz;
        tune.step=TuneStep::Readback;
        refreshBandSelector();
        confirmTune();
    }
    void confirmTune()
    {
        if (tune.step!=TuneStep::Readback || dialHz!=tune.hz || digitalMode()!=tune.mode) return;
        if (tune.restore==RestoreTx::Off) { endTune(); return; }
        // Require a new measurement validity check for this exact change.
        // A periodic status reply may be queued from the previous band.
        tune.step=TuneStep::Calibration;
        forgetMeasurement();
        sendLive({{"op","status"},{"request_id",double(tune.id)}});
    }
    void restoreAfterTune()
    {
        const bool real=tune.restore==RestoreTx::Live;
        const auto band=tune.band;
        const auto settings=Ft8PracticeSettings::load();
        if (tune.restore==RestoreTx::Off || !isVisible() || setup->isVisible() || live!=real ||
            busyLive() || practiceLock || !txConnected() || socket.state()!=QLocalSocket::ConnectedState ||
            dialHz!=tune.hz || digitalMode()!=tune.mode || !settings.hasIdentity() ||
            tune.identity.isEmpty() || stationIdentity(settings)!=tune.identity) {
            endTune("Setup or receiver changed. TX remains off.");
            return;
        }
        const bool measured=measurement==Ft8CalibrationState::Measured && measurementBand==band;
        endTune();
        if (!measured && (real || !settings.calibrated(band))) {
            setEnableHint(band+" needs TX calibration.",real ? "TX Audio Calibration" : "");
            return;
        }
        if (real) enableLive();
        else enablePractice();
    }
    void endTune(const QString &error={})
    {
        const bool checked=tune.step==TuneStep::Calibration;
        tuneTimer.stop();
        tune=BandChange{};
        updateTuneControls();
        if (isVisible()) {
            if (!checked) requestLiveStatus();
            if (!error.isEmpty()) notice(error);
        }
    }
    void setDecodeColumns(bool split)
    {
        decodeDelegate->split=split;
        table->horizontalHeaderItem(2)->setText(split ? "DT" : "DT (s)");
        table->horizontalHeaderItem(3)->setText(split ? "Hz" : "Audio Hz");
        table->setColumnWidth(0,split ? 92 : 104);
        table->setColumnWidth(1,split ? 42 : 58);
        table->setColumnWidth(2,split ? 48 : 70);
        table->setColumnWidth(3,split ? 58 : 98);
        table->setColumnWidth(5,split ? 130 : 264);
        table->viewport()->update();
    }
    void selectTx(int hz)
    {
        txAudioHz = hz;
        waterfall->selectTx(txAudioHz);
        preview->setText(QString(live ? "TX audio %1 Hz" : "TX marker %1 Hz · preview only").arg(txAudioHz));
    }
    bool sequenceRunning() const
    {
        return live ? liveExchange->engaged() || cancelingExchange : exchange->isRunning();
    }
    void chooseCqPeriod(bool even)
    {
        if (!sequenceRunning() && !arming && !measuring && !stopping) {
            QString error;
            if (Ft8PracticeSettings::load().cqEven!=even) {
                if (!Ft8PracticeSettings::merge("sequencing",{{"cqEven",even}},error)) notice(error);
                else {
                    if (liveExchange->isVisible()) liveExchange->close();
                    if (exchange->isVisible()) exchange->close();
                }
            }
        }
        refreshCqPeriod();
    }
    void refreshCqPeriod()
    {
        refreshBandSelector();
        const bool idle=!sequenceRunning();
        for (auto *key : {cqEven,cqOdd}) {
            key->setVisible(idle);
            key->setEnabled(!arming && !measuring && !stopping);
        }
        cqNext->setVisible(idle && !arming && !measuring && !stopping && setupAction->isHidden());
        const auto settings=Ft8PracticeSettings::load();
        updateOperatorCall(settings.call);
        if (!idle) return;
        const bool even=settings.cqEven;
        cqEven->setChecked(even);
        cqOdd->setChecked(!even);
        const auto now=QDateTime::currentMSecsSinceEpoch();
        const auto due=Ft8Timing::nextSlot(now,even,ft4);
        const auto utc=Ft8Timing::timeAt(due);
        const QString group=ft4 ? (even ? "Even" : "Odd") : (even ? ":00/:30" : ":15/:45");
        cqNext->setText(QString("CQ %1 · %2 %3 UTC").arg(group,
                         due<=now ? "open since" : "next",utc));
    }
    void updateSequenceControls()
    {
        const bool active=sequenceRunning();
        refreshCqPeriod();
        const QString caption=active ? QStringLiteral("TX Sequence") : QStringLiteral("CQ");
        if (cq->text()!=caption) cq->setText(caption);
        if (active && !cancelingExchange) {
            const int hz=live ? liveExchange->transmitHz() : exchange->transmitHz();
            if (hz!=txAudioHz) selectTx(hz);
        }
    }
    bool reopenExchange()
    {
        if (live) {
            if (cancelingExchange) return true;
            if (!liveExchange->engaged()) return false;
            liveExchange->show();
            return true;
        }
        if (!exchange->isRunning()) return false;
        exchange->show();
        return true;
    }
    static QString stationHint() { return QStringLiteral("Tap a station to follow · Hold to reply"); }
    void chooseStation(int row,bool reply)
    {
        auto *item=table->item(row,4);
        if (!item || tuning()) return;
        follow(item->data(Qt::UserRole).toString());
        selectDecode(row);
        if (switchLiveStation(item,reply)) return;
        if (!live && (exchange->isRunning() || exchange->isVisible())) {
            const auto decode=QJsonObject::fromVariantMap(item->data(Qt::UserRole+1).toMap());
            const auto station=Ft8PracticeQso::sender(decode);
            if (station!=exchange->contact()) {
                // RX is usable while practising. Retire an old preview before
                // TX Enable can start it, or switch an active simulated reply.
                if (exchange->isRunning()) {
                    const auto options=Ft8PracticeSettings::load();
                    if (station.isEmpty() || station==options.call) return;
                    reply=true;
                }
                exchange->close();
            }
        }
        if (!reply) {
            if (!sequenceRunning() && !Ft8PracticeSettings::load().holdTx)
                selectTx(table->item(row,3)->text().toInt());
            return;
        }
        if (reopenExchange()) return;
        checkEnabledSettings();
        const auto options=Ft8PracticeSettings::load();
        const auto decode=QJsonObject::fromVariantMap(item->data(Qt::UserRole+1).toMap());
        if (!options.holdTx) selectTx(decode.value("hz").toInt());
        if (live) liveExchange->openExchange(decode,false,txAudioHz,options,liveArmed);
        else exchange->openReply(decode,txAudioHz,options,bool(practiceLock));
    }
    bool switchLiveStation(QTableWidgetItem *item,bool reply)
    {
        if (!live || !liveArmed || !sequenceRunning()) return false;
        if (cancelingExchange && nextStation.isEmpty()) return true;
        const auto row=QJsonObject::fromVariantMap(item->data(Qt::UserRole+1).toMap());
        if (!liveExchange->canReplyTo(row,Ft8PracticeSettings::load())) {
            notice("Choose a recent decode from another station");
            return true;
        }
        const QString call=Ft8PracticeQso::sender(row);
        if (!cancelingExchange && call==liveExchange->contact()) {
            if (reply) liveExchange->show();
            return true;
        }
        cancelExchange(row);
        return true;
    }
    void cancelExchange(const QJsonObject &replacement,const QString &reason={})
    {
        if (!liveArmed || !exchangeId) return;
        const bool alreadyCanceling=cancelingExchange;
        cancelingExchange=true;
        nextStation=replacement;
        exchangeStopReason=reason;
        if (!replacement.isEmpty()) liveExchange->switchingTo(Ft8PracticeQso::sender(replacement));
        else {
            updateSequenceControls();
            if (reason.isEmpty() || reason=="Exchange halted") notice("Halting exchange…");
        }
        if (!alreadyCanceling)
            sendLive(QJsonObject{{"op","cancel_exchange"},{"exchange_id",double(exchangeId)}});
    }
    void exchangeHalted()
    {
        const auto row=nextStation;
        const QString reason=exchangeStopReason.isEmpty() ? QStringLiteral("Exchange halted") : exchangeStopReason;
        clearExchangeRequest();
        liveExchange->backendStopped(reason);
        if (row.isEmpty()) { notice(reason); return; }
        checkEnabledSettings();
        if (!liveArmed) return;
        const auto options=Ft8PracticeSettings::load();
        if (!liveExchange->canReplyTo(row,options)) { notice("Choose a more recent decode"); return; }
        if (!options.holdTx) selectTx(row.value("hz").toInt());
        liveExchange->openExchange(row,false,txAudioHz,options,true);
    }
    void clearExchangeRequest()
    {
        cancelingExchange=false;
        exchangeId=0;
        nextStation={};
        exchangeStopReason.clear();
    }
    static QString stationIdentity(const Ft8PracticeSettings &settings)
    {
        // Each exchange snapshots its sequencing choices. Editing those or
        // a practice calibration on the other display must not disarm live TX.
        if (!settings.hasIdentity()) return {};
        return settings.call+" "+settings.grid;
    }
    void disarmPractice()
    {
        if (exchange) {
            if (exchange->isRunning()) exchange->halt();
            exchange->close();
        }
        practiceLock.reset();
        if (live && (busyLive() || stopping)) return;
        identityAtEnable.clear();
        txEnable->setChecked(false);
        mode->setText("Receive Only");
        mode->setStyleSheet(QString());
    }
    void notice(const QString &message)
    {
        status->setText(message);
        noticeUntil = QDateTime::currentMSecsSinceEpoch() + 4500;
    }
    void checkEnabledSettings()
    {
        if (!liveArmed && !arming && !practiceLock) return;
        const auto settings=Ft8PracticeSettings::load();
        const bool changed=identityAtEnable.isEmpty() || stationIdentity(settings)!=identityAtEnable;
        if ((liveArmed || arming) && changed) {
            haltLive("Setup changed · live TX disabled"); return;
        }
        const auto band=Ft8PracticeSettings::bandForHz(dialHz);
        if (practiceLock && (changed || (!settings.calibrated(band) &&
            (measurementBand!=band || measurement!=Ft8CalibrationState::Measured)))) {
            disarmPractice();
            notice("Setup changed · practice TX disabled");
        }
    }
    void enablePractice()
    {
        disarmPractice();
        const auto options = Ft8PracticeSettings::load();
        if (!options.hasIdentity()) {
            setup->openStation();
            return;
        }
        const auto band = Ft8PracticeSettings::bandForHz(dialHz);
        if (band.isEmpty() || !dialHz || socket.state()!=QLocalSocket::ConnectedState) {
            notice("Waiting for a supported band and receiver connection");
            return;
        }
        if (!options.calibrated(band) && (measurement!=Ft8CalibrationState::Measured || measurementBand!=band)) {
            setup->openCalibration();
            return;
        }
        auto lock = std::unique_ptr<QLockFile>(new QLockFile(
            QFileInfo(Ft8PracticeSettings::settingsPath()).absolutePath()+"/practice-tx.lock"));
        lock->setStaleLockTime(0);
        if (!lock->tryLock()) {
            notice("Practice TX is in use on the other display or the trial directory is unavailable");
            return;
        }
        if (QFileInfo::exists(QFileInfo(Ft8PracticeSettings::settingsPath()).absolutePath()+"/uninstall.pending")) {
            notice("FT8/FT4 removal is in progress");
            return;
        }
        identityAtEnable=stationIdentity(options);
        practiceLock = std::move(lock);
        selectTx(txAudioHz);
        txEnable->setChecked(true);
        mode->setText("Transmit Enabled");
        mode->setStyleSheet("color:#ffb16b;");
    }

    QLabel *label(const QString &value,const QString &name)
    {
        auto *w = new QLabel(value,this);
        w->setObjectName(name);
        w->setTextFormat(Qt::PlainText);
        return w;
    }

    void reset(const QString &reason=QStringLiteral("Receiver stream reset"))
    {
        table->cancelPress();
        if (tune.step==TuneStep::Calibration) endTune("Receiver reset. TX remains off.");
        haltLive(measuring ? "Receiver stream reset during calibration" : reason);
        liveExchange->close();
        disarmPractice();
        dialHz = 0;
        forgetMeasurement();
        clearEnableHint();
        txAudioHz = 1500;
        table->setRowCount(0);
        followedCall.clear();
        lastSlotCount = -1;
        selected->setText(stationHint());
        preview->clear();
        dial->clear();
        refreshBandSelector();
        waterfall->clear();
    }
    void updateSlotClock()
    {
        const auto now=QDateTime::currentDateTimeUtc();
        clock->setText(now.toString("HH:mm:ss 'UTC'"));
        const QString count=lastSlotCount<0 ? QString() : QString("%1 decoded   ·   ").arg(lastSlotCount);
        const qint64 elapsed=now.toMSecsSinceEpoch()%Ft8Timing::period(ft4);
        slot->setText(count+(ft4 ? QString("Slot %1/7.5 s").arg((elapsed/500+1)*.5,0,'f',1)
                                  : QString("Slot %1/15 s").arg(elapsed/1000+1)));
    }
    void refresh()
    {
        checkEnabledSettings();
        refreshCqPeriod();
        updateSlotClock();
        if (txConnected()) {
            if (busyLive()) sendLive(QJsonObject{{"op","ping"}});
            else requestLiveStatus();
        } else if (txSocket.state()==QLocalSocket::UnconnectedState) {
            txSocket.connectToServer(qEnvironmentVariable("K4_FT8_TX_SOCKET","/run/k4-ft8-test/tx.sock"));
        }
        if (socket.state() == QLocalSocket::UnconnectedState) {
            const QString path = qEnvironmentVariable("K4_FT8_SOCKET","/run/k4-ft8-test/receiver.sock");
            socket.connectToServer(path, QIODevice::ReadOnly);
        }
    }
    void selectDecode(int row)
    {
        const auto *msg=table->item(row,4);
        const QString call=msg->data(Qt::UserRole).toString();
        const int hz=table->item(row,3)->text().toInt();
        selectedLocation=table->model()->index(row,5);
        QString text=QString("RX   %1   ·   %2 Hz").arg(call.isEmpty() ? msg->text() : call).arg(hz);
        const auto *location=table->item(row,5);
        if (!location->text().isEmpty()) {
            // Show the full country/zone and any grid/state line, without
            // the separate ALLCALL7 membership note from the hover text.
            QString detail=location->toolTip().section('\n',0,0);
            const QString grid=location->toolTip().section('\n',1,1);
            if (grid.contains(" · ")) detail+=" · "+grid;
            text+="   ·   "+(detail.isEmpty() ? location->text() : detail);
        }
        selected->setText(text);
        waterfall->selectRx(hz);
    }
    void styleMessage(QTableWidgetItem *item)
    {
        if (item->data(Qt::BackgroundRole).isValid()) return; // Directed reply takes precedence.
        const bool followed = !followedCall.isEmpty() && item->data(Qt::UserRole).toString()==followedCall;
        QFont font = table->font();
        font.setBold(followed);
        item->setFont(font);
        if (item->text().startsWith("CQ ")) return;
        if (followed) item->setForeground(QColor("#a2f5cf"));
        else item->setData(Qt::ForegroundRole,QVariant());
    }
    void updateOperatorCall(const QString &call)
    {
        // Setup is shared by LCD and HDMI. Restyle retained rows in place
        // when the identity changes, without replaying them to the sequencer.
        const auto next=call.trimmed().toUpper();
        if (operatorCall==next) return;
        operatorCall=next;
        for (int row=0;row<table->rowCount();++row) styleReply(row);
    }
    void styleReply(int row)
    {
        auto *msg=table->item(row,4);
        const bool reply=addressedTo(msg->text(),msg->data(Qt::UserRole).toString(),operatorCall);
        if (reply==msg->data(Qt::BackgroundRole).isValid()) return;
        QFont bold=table->font();
        bold.setBold(true);
        for (int col=0;col<table->columnCount();++col) {
            auto *cell=table->item(row,col);
            if (reply) {
                cell->setFont(bold);
                cell->setBackground(QColor("#ffeb3b"));
                cell->setForeground(QColor(Qt::black));
            } else {
                cell->setData(Qt::FontRole,QVariant());
                cell->setData(Qt::BackgroundRole,QVariant());
                cell->setData(Qt::ForegroundRole,QVariant());
            }
        }
        if (!reply) styleMessage(msg);
    }
    void colorCq(int row,bool worked)
    {
        const QColor color(worked ? "#ff9f9f" : "#70f6a3");
        for (int col=0;col<table->columnCount();++col) table->item(row,col)->setForeground(color);
    }
    void setLocation(QTableWidgetItem *cell,const QJsonObject &event)
    {
        const auto full=event.value("location").toString();
        cell->setToolTip(event.value("location_tip").toString(full));
        cell->setText(full);
        cell->setData(Qt::UserRole+1,event.value("short_location").toString());
    }
    void follow(const QString &call)
    {
        if (call == followedCall) return;
        followedCall = call;
        for (int row=0; row<table->rowCount(); ++row)
            styleMessage(table->item(row,4));
    }
    void receive()
    {
        pending += socket.readAll();
        bool addedDecodes=false;
        int end;
        while ((end = pending.indexOf('\n')) >= 0) {
            const auto event = QJsonDocument::fromJson(pending.left(end)).object();
            pending.remove(0,end+1);
            if (apply(event)) addedDecodes=true;
        }
        if (addedDecodes) table->scrollToBottom();
        if (pending.size() > 65536) socket.abort();
    }
    // Spectrum and status updates leave the operator's scroll position alone.
    bool apply(const QJsonObject &event)
    {
        const auto type = event.value("type").toString();
        if (type == "reset") {
            reset(event.value("reason").toString("Receiver stream reset"));
        } else if (type == "status") {
            receiverText=event.value("text").toString();
            if (enableHint.isEmpty() && QDateTime::currentMSecsSinceEpoch()>=noticeUntil)
                status->setText(receiverText);
            const qint64 f = qint64(event.value("dial_hz").toDouble());
            // A normal 9205 retune can reset the waterfall and briefly
            // repeat the old dial. A null dial signals loss of the stream.
            if (f<=0 && tuning() && tune.restore!=RestoreTx::Off) {
                tune.restore=RestoreTx::Off;
                if (tune.step==TuneStep::Calibration) endTune("Receiver lost. TX remains off.");
                else updateTuneControls();
            }
            const bool useFt4=event.value("mode").toString("FT8")=="FT4";
            const bool changed=f!=dialHz || useFt4!=ft4;
            if (dialHz && changed) {
                waterfall->cancelPress();
                table->cancelPress();
                if (tune.step==TuneStep::Calibration) endTune("K4 dial changed. TX remains off.");
                haltLive(measuring ? "Dial frequency changed during calibration" : "K4 dial changed");
                liveExchange->close();
                disarmPractice(); forgetMeasurement(); clearEnableHint();
            }
            dialHz = f;
            if (f>0) applyProtocol(useFt4);
            if (changed) { updateLiveSetup(); requestLiveStatus(); refreshEnableHint(); }
            dial->setText(f>0 ? QString("%1 MHz").arg(f/1e6,0,'f',6) : QString());
            refreshBandSelector();
            confirmTune();
        } else if (type == "spectrum") {
            waterfall->addSpectrum(event);
        } else if (type == "slot") {
            if (event.value("mode").toString("FT8")!=digitalMode()) return false;
            lastSlotCount = event.value("count").toInt();
            if (live) liveExchange->onSlot(event.value("utc").toDouble());
        } else if (type == "worked") {
            const auto call=event.value("call").toString();
            const bool worked=event.value("worked").toBool();
            if (!call.isEmpty() || !worked) {
                for (int row=0; row<table->rowCount(); ++row) {
                    auto *msg=table->item(row,4);
                    if (msg->text().startsWith("CQ ") && (call.isEmpty() || msg->data(Qt::UserRole).toString()==call))
                        colorCq(row,worked);
                }
            }
        } else if (type == "location") {
            const auto message=event.value("message").toString();
            for (int row=0; row<table->rowCount(); ++row) {
                if (table->item(row,4)->text()!=message) continue;
                setLocation(table->item(row,5),event);
                if (selectedLocation.row()==row) selectDecode(row);
            }
        } else if (type == "decode" && !event.value("message").toString().isEmpty()) {
            if (event.value("mode").toString("FT8")!=digitalMode()) return false;
            addDecode(event);
            if (live) liveExchange->onDecode(event);
            return true;
        }
        return false;
    }
    void addDecode(const QJsonObject &event)
    {
        if (table->rowCount() >= 480)
            table->removeRow(table->currentRow()==0 ? 1 : 0);
        const int row = table->rowCount();
        table->insertRow(row);
        const qint64 utc = qRound64(event.value("utc").toDouble()*1000.);
        const QString message = event.value("message").toString();
        const QString call = sendingCall(event);
        const int hz = event.value("hz").toInt();
        const QStringList columns = {Ft8Timing::timeAt(utc),
                                     event.value("snr").isDouble() ? QString::number(event.value("snr").toInt()) : QString("—"),
                                     QString::number(event.value("dt").toDouble(),'f',1),
                                     QString::number(hz),message,QString()};
        for (int i=0; i<columns.size(); ++i) {
            auto *item = new QTableWidgetItem(columns.at(i));
            if (i==0 && ft4) {
                QFont font=table->font();
                font.setPixelSize(16);
                item->setFont(font);
            }
            if (i<4) item->setTextAlignment(Qt::AlignCenter);
            else if (i==4) {
                item->setData(Qt::UserRole,call);
                item->setData(Qt::UserRole+1,event.toVariantMap());
                styleMessage(item);
            } else setLocation(item,event);
            table->setItem(row,i,item);
        }
        if (message.startsWith("CQ ")) colorCq(row,event.value("worked").toBool());
        else styleReply(row);
        if (!followedCall.isEmpty() && call==followedCall) selectDecode(row);
    }

    QLocalSocket socket;
    Ft8LookupUpdate *lookupUpdate;
    DecodeDelegate *decodeDelegate=nullptr;
    QPersistentModelIndex selectedLocation;
    QTimer tick,slotTick;
    QByteArray pending;
    QString followedCall,operatorCall;
    std::unique_ptr<QLockFile> practiceLock;
    QString identityAtEnable;
    qint64 dialHz = 0, noticeUntil = 0;
    int txAudioHz = 1500;
    Ft8PracticeSetup *setup = nullptr;
    Ft8PracticeExchange *exchange = nullptr;
    QPushButton *txEnable,*cq,*cqEven,*cqOdd;
    QLabel *cqNext,*receipt;
    QTimer receiptTimer;
    QLabel *mode;
    int lastSlotCount = -1;
    QLabel *dial, *clock, *slot, *status, *selected, *preview;
    Ft8BandSelector *bands,*protocol;
    bool ft4=false;
    QJsonObject menus;
    QString pendingProtocol;
    QTimer tuneTimer;
    qint64 nextTuneId=0;
    DecodeTable *table;
    AudioWaterfall *waterfall;
    LiveExchange *liveExchange;
    QPushButton *modeSwitch;
    QLocalSocket txSocket;
    QByteArray txPending;
    bool live=false, liveArmed=false, arming=false, measuring=false, stopping=false;
    qint64 operationId=0, nextOperationId=0;
    bool cancelingExchange=false;
    qint64 exchangeId=0,nextExchangeId=0;
    QJsonObject nextStation;
    QString exchangeStopReason;
    Ft8CalibrationState measurement=Ft8CalibrationState::Unknown;
    QString measurementBand,liveText,checkDetail,enableHint,receiverText,operationBand,stopReason;
    QMap<QString,QString> lastCalibration;
    QPushButton *setupAction;
    bool awaitingCalibrationStatus=false;
    int liveAlc=0;

    bool txConnected() const { return txSocket.state()==QLocalSocket::ConnectedState; }
    bool busyLive() const { return liveArmed || arming || measuring || stopping; }
    void setLiveMode(bool value)
    {
        live=value;
        modeSwitch->setText(live ? "Live RF ▾" : "Practice ▾");
        modeSwitch->setToolTip(live ? "Switch to Practice" : "Switch to Live RF");
        setup->setLive(live);
        clearEnableHint();
        preview->clear();
    }
    void updateLiveSetup()
    {
        const QString band=Ft8PracticeSettings::bandForHz(dialHz);
        QString message=measuring ? liveText : lastCalibration.value(band);
        if (!measuring && !checkDetail.isEmpty() && measurement==Ft8CalibrationState::Unknown) {
            if (!message.isEmpty()) message+="\n";
            message+=checkDetail;
        }
        setup->liveStatus(txConnected(),measuring,measurement,measurementBand,message,liveAlc);
    }
    void forgetMeasurement()
    {
        measurement=Ft8CalibrationState::Unknown;
        measurementBand.clear(); checkDetail.clear(); liveAlc=0;
    }
    void requestLiveStatus()
    {
        if (!tuning() && !busyLive() && txConnected() && dialHz)
            sendLive(QJsonObject{{"op","status"}});
    }
    void clearEnableHint()
    {
        enableHint.clear(); awaitingCalibrationStatus=false; setupAction->hide();
        if (!receiverText.isEmpty()) status->setText(receiverText);
    }
    void setEnableHint(const QString &text,const QString &action={})
    {
        enableHint=text; status->setText(text);
        setupAction->setText(action); setupAction->setVisible(!action.isEmpty());
        if (!action.isEmpty()) cqNext->hide();
    }
    void refreshEnableHint()
    {
        if (!awaitingCalibrationStatus) return;
        const QString band=Ft8PracticeSettings::bandForHz(dialHz);
        if (band.isEmpty() || !txConnected() || measurementBand!=band || measurement==Ft8CalibrationState::Unknown) {
            setEnableHint(checkDetail.isEmpty() ? QString("Checking K4 dial and measured TX calibration…") : checkDetail);
        } else if (measurement==Ft8CalibrationState::Measured) {
            setEnableHint(band+" calibration ready. Tap TX Enable.");
        } else {
            setEnableHint(measurement==Ft8CalibrationState::Mismatch ?
                band+" TX audio settings changed. Recalibrate." : band+" needs a measured TX calibration.",
                "TX Audio Calibration");
        }
    }
    void liveStopLocally(const QString &reason)
    {
        const bool wasBusy=busyLive();
        const bool hadExchange=liveExchange->engaged() || cancelingExchange;
        clearExchangeRequest();
        arming=false; liveArmed=false; measuring=false; stopping=false;
        operationId=0;
        txEnable->setEnabled(!tuning());
        if (wasBusy && hadExchange) liveExchange->backendStopped(reason);
        if (live) {
            txEnable->setChecked(false);
            mode->setText("Receive Only"); mode->setStyleSheet(QString());
        }
        if (wasBusy && !reason.isEmpty()) {
            liveText=reason;
            notice(reason);
        }
        updateLiveSetup();
        refreshBandSelector();
    }
    void haltLive(const QString &reason)
    {
        if (!busyLive() || stopping) return;
        stopping=true;
        liveArmed=false;
        arming=false;
        const bool hadExchange=liveExchange->engaged() || cancelingExchange;
        clearExchangeRequest();
        if (hadExchange) liveExchange->backendStopped("Stopping live TX…");
        txEnable->setChecked(false);
        if (live) { mode->setText("Stopping…"); txEnable->setEnabled(false); }
        // User navigation and an explicit off switch are useful in the
        // controller history but should not install a persistent error hint.
        stopReason=(reason=="Operator disabled TX" || reason=="Left FT8/FT4" ||
                    reason=="Opened FT8/FT4 Setup") ? QString() : reason;
        liveText=stopReason.isEmpty() ? QString("Stopping live TX…") : reason+" · stopping…";
        updateLiveSetup();
        sendLive(QJsonObject{{"op","halt"},{"reason",reason}});
    }
    void sendLive(QJsonObject command)
    {
        if (!txConnected()) { liveStopLocally("Live TX service unavailable"); return; }
        command.insert("dial_hz",double(dialHz));
        const QString op=command.value("op").toString();
        if (op=="arm" || op=="calibrate" || op=="send" || op=="tx_offset")
            command.insert("mode",digitalMode());
        if (operationId && op!="status") command.insert("operation_id",double(operationId));
        if (op=="arm" || op=="send") {
            const auto settings=Ft8PracticeSettings::load();
            command.insert("call",settings.call); command.insert("grid",settings.grid);
        }
        if (txSocket.write(QJsonDocument(command).toJson(QJsonDocument::Compact)+'\n')<0) {
            txSocket.abort(); liveStopLocally("Live TX service disconnected"); return;
        }
        txSocket.flush();
    }
    void enableLive(bool fromHeader=false)
    {
        if (busyLive()) return;
        const auto options=Ft8PracticeSettings::load();
        clearEnableHint();
        if (!options.hasIdentity()) { setEnableHint("Save your callsign and grid before enabling TX.","Station Setup"); return; }
        if (!dialHz || !txConnected() || socket.state()!=QLocalSocket::ConnectedState ||
            measurement!=Ft8CalibrationState::Measured || measurementBand!=Ft8PracticeSettings::bandForHz(dialHz)) {
            awaitingCalibrationStatus=true;
            refreshEnableHint(); requestLiveStatus(); return;
        }
        if (liveExchange->hasReplyPreview() && followedCall!=liveExchange->contact())
            liveExchange->close();
        liveExchange->requestPreview(fromHeader);
        identityAtEnable=stationIdentity(options); arming=true; stopReason.clear();
        operationId=++nextOperationId;
        mode->setText("Checking K4…");
        refreshBandSelector();
        sendLive(QJsonObject{{"op","arm"}});
    }
    void receiveTx()
    {
        txPending+=txSocket.readAll();
        while (txPending.contains('\n')) {
            const int n=txPending.indexOf('\n');
            const auto event=QJsonDocument::fromJson(txPending.left(n)).object();
            txPending.remove(0,n+1);
            if (event.value("type").toString()=="ft8_tune") {
                tuneReply(event);
                continue;
            }
            if (event.value("type").toString()=="tx_offset") {
                // A delayed failure for an older click, slot or station
                // must not roll back the marker or affect the exchange.
                if (liveArmed && !cancelingExchange && exchangeId && !event.value("ok").toBool() &&
                    qint64(event.value("operation_id").toDouble())==operationId &&
                    qint64(event.value("exchange_id").toDouble())==exchangeId &&
                    liveExchange->matchesOffset(event)) {
                    const auto reason=event.value("text").toString();
                    notice(reason.isEmpty() ? QString("TX audio change not confirmed") : reason);
                }
                continue;
            }
            if (event.value("type").toString()!="tx") continue;
            // A delayed terminal response from a halted attempt must not turn
            // off the operation the operator has since started on this socket.
            if (event.contains("operation_id") &&
                qint64(event.value("operation_id").toDouble())!=operationId) continue;
            const auto state=event.value("state").toString();
            const qint64 replyExchange=qint64(event.value("exchange_id").toDouble());
            if (state=="error" && replyExchange && replyExchange!=exchangeId && !stopping &&
                !event.value("operation_ended").toBool()) continue;
            const auto text=event.value("text").toString();
            const QString band=event.value("band").toString();
            if (tuning() && (state=="stopped" || state=="error")) {
                // Only the old controller's final stop notification permits
                // a tune. An exchange halt by itself does not release PTT.
                const bool released=tune.step==TuneStep::Stopping && stopping && state=="stopped" &&
                        tune.stopId>0 && qint64(event.value("operation_id").toDouble())==tune.stopId;
                liveStopLocally({});
                stopReason.clear();
                if (!released) {
                    endTune(text.isEmpty() ? QString("K4 stop not confirmed. Check receive.") : text);
                    continue;
                }
                tune.step=TuneStep::Waiting;
                updateTuneControls();
                dispatchTune();
                continue;
            }
            if (state=="ready") {
                if (tuning()) {
                    if (tune.step!=TuneStep::Calibration || qint64(event.value("request_id").toDouble())!=tune.id)
                        continue;
                    if (band!=tune.band || qint64(event.value("dial_hz").toDouble())!=tune.hz) {
                        endTune("K4 band check failed. TX remains off.");
                        continue;
                    }
                } else if (event.contains("request_id")) continue;
                if (busyLive() || band.isEmpty() || band!=Ft8PracticeSettings::bandForHz(dialHz) ||
                    (event.contains("dial_hz") && qint64(event.value("dial_hz").toDouble())!=dialHz)) continue;
                measurementBand=band;
                const auto result=event.value("calibration_state").toString();
                if (result=="measured") measurement=Ft8CalibrationState::Measured;
                else if (result=="mismatch") measurement=Ft8CalibrationState::Mismatch;
                else if (result=="missing") measurement=Ft8CalibrationState::Missing;
                else if (!tuning() && result.isEmpty() && event.value("calibrated").isBool()) {
                    // The first live backend reported saved-band existence only.
                    // It rechecks the actual radio inputs on every arm request.
                    measurement=event.value("calibrated").toBool() ? Ft8CalibrationState::Measured : Ft8CalibrationState::Missing;
                } else measurement=Ft8CalibrationState::Unknown;
                checkDetail=measurement==Ft8CalibrationState::Unknown ? text : QString();
                refreshEnableHint();
                if (tune.step==TuneStep::Calibration) restoreAfterTune();
            }
            const auto last=event.value("last_calibration").toObject();
            if (!last.isEmpty() && last.value("band").toString()==band) {
                const auto when=QDateTime::fromString(last.value("utc").toString(),Qt::ISODate);
                const auto stage=last.value("stage").toString();
                const auto detail=last.value("text").toString();
                if (!detail.isEmpty()) {
                    QString result="Last measurement";
                    if (when.isValid()) result+=" at "+when.toUTC().toString("HH:mm:ss 'UTC'");
                    if (last.value("state").toString()!="calibrated" || !when.isValid()) result+=" · "+detail;
                    else if (last.value("drive_db").isDouble())
                        result+=QString(" · %1 dB drive").arg(last.value("drive_db").toDouble(),0,'f',1);
                    if (!stage.isEmpty() && last.value("state").toString()=="error") result+=" ("+stage+")";
                    lastCalibration.insert(band,result);
                }
            }
            if (state=="armed" && arming) {
                arming=false; liveArmed=true; txEnable->setChecked(true);
                refreshCqPeriod();
                mode->setText("Transmit Enabled"); mode->setStyleSheet("color:#ffb16b;");
                selectTx(txAudioHz);
                checkEnabledSettings();
                if (liveArmed && !event.value("utc_synced").toBool(true))
                    notice("UTC sync unconfirmed. Check the K4 clock.");
                if (liveExchange->hasReplyPreview() && followedCall!=liveExchange->contact())
                    liveExchange->close();
                if (liveArmed && live && isVisible() && !tuning() && !setup->isVisible() &&
                    socket.state()==QLocalSocket::ConnectedState)
                    liveExchange->startRequestedPreview(Ft8PracticeSettings::load());
            } else if (state=="calibrating" && measuring) {
                liveAlc=event.value("alc").toInt();
                liveText=text;
                if (event.value("drive_db").isDouble())
                    liveText+=QString("   ·   %1 dB drive").arg(event.value("drive_db").toDouble(),0,'f',1);
            } else if (state=="calibrated" && measuring && !stopping) {
                measuring=false; operationId=0; liveText=text; liveAlc=event.value("alc").toInt(liveAlc);
                if (last.isEmpty()) lastCalibration.insert(operationBand,text);
                forgetMeasurement(); requestLiveStatus();
            } else if (state=="error" || state=="stopped") {
                const bool wasMeasuring=measuring;
                QString reason=state=="stopped" && !stopReason.isEmpty() ? stopReason : text;
                if (reason.isEmpty()) reason="Live TX stopped";
                if (wasMeasuring && last.isEmpty()) lastCalibration.insert(operationBand,reason);
                liveStopLocally(reason);
                if (state=="error" || (!wasMeasuring && !stopReason.isEmpty())) {
                    setEnableHint(reason);
                    if (state=="error" && liveExchange->isVisible()) liveExchange->close();
                }
                if (wasMeasuring) { forgetMeasurement(); requestLiveStatus(); }
                stopReason.clear();
            } else if (liveArmed && exchangeId && replyExchange==exchangeId) {
                if (state=="exchange_halted" && cancelingExchange) exchangeHalted();
                else if (state=="exchange_halted" && liveExchange->replacingPending()) {
                    clearExchangeRequest();
                    checkEnabledSettings();
                    if (liveArmed) liveExchange->pendingCanceled();
                }
                else if (state=="exchange_halted" && event.value("missed_slot").toBool()) {
                    // The controller confirmed RX without keying. Do not retry
                    // this message or carry the exchange into a later period.
                    clearExchangeRequest();
                    const auto reason="Missed "+digitalMode()+" start window";
                    liveExchange->backendStopped(reason);
                    notice(reason);
                }
                else if (!cancelingExchange) liveExchange->onTransport(event);
            }
            updateLiveSetup();
        }
        if (txPending.size()>65536) txSocket.abort();
    }
};
} // namespace
