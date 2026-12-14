#pragma once

#include <QtCore/QJsonArray>
#include <QtCore/QJsonObject>
#include <QtGui/QKeyEvent>
#include <QtGui/QPainter>
#include <QtGui/QWheelEvent>
#include <QtWidgets/QComboBox>
#include <QtWidgets/QListView>
#include <QtWidgets/QStyledItemDelegate>
#include <functional>

// The closed button shows the band only. The popup has two aligned columns
// so every dial frequency is readable without widening the FT8 header.
class Ft8BandSelector final : public QComboBox
{
    class Channels final : public QStyledItemDelegate
    {
    public:
        using QStyledItemDelegate::QStyledItemDelegate;
        QSize sizeHint(const QStyleOptionViewItem &,const QModelIndex &) const override
        { return QSize(parent()->property("protocol").toBool() ? 106 : 220,42); }
        void paint(QPainter *painter,const QStyleOptionViewItem &option,const QModelIndex &index) const override
        {
            const bool active=option.state & QStyle::State_Selected;
            const QRect box=option.rect.adjusted(14,0,-14,0);
            painter->save();
            painter->fillRect(option.rect,QColor(active ? "#235574" : "#10202d"));
            painter->fillRect(option.rect.left(),option.rect.bottom(),option.rect.width(),1,QColor("#354e61"));
            QFont font=option.font;
            font.setPixelSize(18);
            font.setBold(true);
            painter->setFont(font);
            painter->setPen(QColor(active ? "#ffffff" : "#87deff"));
            painter->drawText(box,Qt::AlignVCenter|Qt::AlignLeft,index.data(Qt::UserRole).toString());
            font.setBold(false);
            painter->setFont(font);
            painter->setPen(Qt::white);
            painter->drawText(box,Qt::AlignVCenter|Qt::AlignRight,index.data().toString().section(' ',1).trimmed());
            painter->restore();
        }
    };
public:
    explicit Ft8BandSelector(QWidget *parent,bool protocol=false) : QComboBox(parent), protocol(protocol)
    {
        setObjectName(protocol ? "k4Ft8Protocol" : "k4Ft8Band");
        setProperty("protocol",protocol);
        setToolTip(protocol ? "Switch between FT8 and FT4" : "Set the main receiver to the selected channel in DATA A");
        setFixedSize(protocol ? 77 : 90,43);
        setSizeAdjustPolicy(QComboBox::AdjustToMinimumContentsLengthWithIcon);
        setMaxVisibleItems(12);
        setStyleSheet("QComboBox {combobox-popup:0; font:bold 17px sans-serif;}"
                      "QListView {background:#10202d; border:1px solid #70899a; outline:0;}");
        auto *list=new QListView(this);
        list->setMinimumWidth(protocol ? 110 : 224);
        list->setUniformItemSizes(true);
        list->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
        setView(list);
        setItemDelegate(new Channels(this));
        if (protocol) {
            addItem("FT8","FT8");
            addItem("FT4","FT4");
        }
        setEnabled(false);
    }

    void setChannels(const QJsonArray &channels)
    {
        if (channels.isEmpty()) return;
        clear();
        for (const auto &entry : channels) {
            const auto channel=entry.toObject();
            const QString band=channel.value("band").toString();
            const int hz=channel.value("hz").toInt();
            if (band.isEmpty() || hz<=0) continue;
            const QString frequency=QString::number(hz/1e6,'f',hz%1000 ? 6 : 3);
            addItem(band+"    "+frequency+" MHz",band);
            setItemData(count()-1,hz,Qt::UserRole+1);
        }
    }

    void showPopup() override
    {
        if (!isEnabled() || count()==0) return;
        QComboBox::showPopup();
        // The LCD and HDMI can have different screen origins. Keep all
        // eleven rows inside the page, below the header, on either display.
        auto *popup=view()->window();
        if (popup!=window() && popup->isVisible())
            popup->move(mapToGlobal(QPoint(protocol ? 0 : width()-popup->width(),height()+2)));
    }
    void hidePopup() override
    {
        QComboBox::hidePopup();
        if (dismissed) dismissed();
    }
    std::function<void()> dismissed;
protected:
    void keyPressEvent(QKeyEvent *event) override
    {
        // Qt normally commits arrow keys and type-ahead immediately on a
        // focused, collapsed combo. Require an explicit choice in the list.
        if (!view()->isVisible()) {
            switch (event->key()) {
            case Qt::Key_Up: case Qt::Key_Down:
            case Qt::Key_Left: case Qt::Key_Right:
            case Qt::Key_Home: case Qt::Key_End:
            case Qt::Key_PageUp: case Qt::Key_PageDown:
            case Qt::Key_Enter: case Qt::Key_Return: case Qt::Key_Space:
                if (!event->isAutoRepeat()) showPopup();
                event->accept();
                return;
            default:
                if (!event->text().isEmpty() && event->text().at(0).isPrint()) {
                    event->ignore();
                    return;
                }
            }
        }
        QComboBox::keyPressEvent(event);
    }
    void wheelEvent(QWheelEvent *event) override
    {
        // Scrolling the RX list past the closed control must never retune.
        event->ignore();
    }
    void paintEvent(QPaintEvent *) override
    {
        QPainter p(this);
        p.setRenderHint(QPainter::Antialiasing);
        const bool enabled=isEnabled();
        p.setBrush(QColor(enabled ? "#1d313f" : "#14212b"));
        p.setPen(QColor(enabled ? (hasFocus() ? "#8ed6ff" : "#70899a") : "#465966"));
        p.drawRoundedRect(rect().adjusted(0,0,-1,-1),4,4);
        p.setPen(QColor(enabled ? "#c6dfef" : "#96a9b6"));
        const auto name=currentData().toString();
        if (protocol) {
            auto f=font();
            f.setPixelSize(21);
            f.setBold(true);
            p.setFont(f);
        }
        p.drawText(rect().adjusted(3,0,-19,0),Qt::AlignCenter,name.isEmpty() ? QString("Band") : name);
        p.setBrush(p.pen().color());
        p.setPen(Qt::NoPen);
        const int x=width()-15,y=height()/2;
        const QPoint triangle[]={{x-5,y-2},{x+5,y-2},{x,y+4}};
        p.drawPolygon(triangle,3);
    }
private:
    const bool protocol;
};
