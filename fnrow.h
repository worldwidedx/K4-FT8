#pragma once

#include <QtCore/QEvent>
#include <QtCore/QPointer>
#include <QtCore/QTimer>
#include <QtCore/QVector>
#include <QtWidgets/QApplication>
#include <QtWidgets/QHBoxLayout>
#include <QtWidgets/QWidget>
#include <array>
#include "fnapp.h"

namespace {
const char fnName[] = "vFrame_H2_V3_Hx_FN";
// KUI uses 196 pixels for these viewports with Fn and 132 with BAND.
constexpr int bandPanHeight = 132;

void setPanelBackground(QWidget *widget)
{
    auto palette = widget->palette();
    palette.setColor(QPalette::Window, Qt::black);
    widget->setPalette(palette);
    widget->setAutoFillBackground(true);
}

// A row is usable without any installed app. The same geometry and panadapter
// handling apply when an app adds buttons to it.
class FnRow final : public QObject
{
public:
    FnRow(QWidget *fn, QWidget *band, QWidget *toolbar, const QVector<K4FnApp *> &apps, const QString &name)
        : QObject(fn), fn(fn), row(new QWidget(fn->parentWidget())),
          band(band), toolbar(toolbar)
    {
        setObjectName(QStringLiteral("k4FnExtension"));
        row->setObjectName(name);
        setPanelBackground(row);
        row->hide();
        fn->installEventFilter(this);
        int slot = 0;
        for (auto *app : apps) {
            if (slot == 7) break;
            auto *key = fn->layout()->itemAt(slot)->widget();
            if (auto *action = app->createButton(fn, row, key, slot)) {
                if (action->parentWidget() != row) continue;
                actions[slot].key = key;
                actions[slot].button = action;
                ++slot;
            }
        }
        const char *panNames[] = {"ogl_RX_PAN_A", "ogl_RX_PAN_B", "frame_RX_PAN_DUAL"};
        for (size_t i = 0; i < pans.size(); ++i) {
            auto *pan = fn->parentWidget()->findChild<QWidget *>(
                QLatin1String(panNames[i]), Qt::FindDirectChildrenOnly);
            pans[i].widget = pan;
            if (pan) pan->installEventFilter(this);
        }

        schedulePlacement();
    }

    ~FnRow() override { delete row.data(); }

protected:
    QWidget *fn;
    QPointer<QWidget> row;
    bool expanded = false;

    bool eventFilter(QObject *object, QEvent *event) override
    {
        if (object == fn && !placing) {
            switch (event->type()) {
            case QEvent::Hide:
                collapse();
                break;
            case QEvent::Show:
            case QEvent::LayoutRequest:
            case QEvent::Resize:
            case QEvent::Move:
                schedulePlacement();
                break;
            default:
                break;
            }
        } else if (expanded && !placing && (event->type() == QEvent::Resize || event->type() == QEvent::Show)) {
            // KUI can resize its pan widgets again when the active receiver changes.
            schedulePlacement();
        }
        return false;
    }

private:
    void schedulePlacement()
    {
        if (placementPending) return;
        placementPending = true;
        QTimer::singleShot(0, this, [this] {
            placementPending = false;
            place();
        });
    }

    void collapse()
    {
        if (row) row->hide();
        if (!expanded) return;
        expanded = false;
        placing = true;
        fn->move(home.topLeft());
        for (auto &pan : pans) {
            if (pan.widget && pan.originalHeight >= 0 && pan.widget->height() == pan.appliedHeight)
                pan.widget->resize(pan.widget->width(), pan.originalHeight);
            pan.originalHeight = -1;
        }
        placing = false;
    }

    void place()
    {
        if (!fn->isVisible() || !band || !toolbar || !row) {
            collapse();
            return;
        }
        // The BAND popup provides the top of a factory-sized two-row tray.
        // The new action row occupies the original Fn popup rectangle.
        if (!expanded || fn->y() != raisedY)
            home = fn->geometry();
        home.setSize(fn->size());
        home.moveLeft(fn->x());
        const int top = band->y();
        if (top < 0 || top + fn->height() > home.top() || home.bottom() >= toolbar->y()) {
            collapse();
            return;
        }
        placing = true;
        fn->layout()->activate();
        raisedY = top;
        fn->move(home.x(), top);
        row->setGeometry(home);
        for (const auto &action : actions) {
            if (action.button && action.key) action.button->setGeometry(action.key->geometry());
        }
        // GL content is composed above ordinary widgets, even after raise().
        // Reserve the same panadapter height used by the factory two-row BAND menu.
        for (auto &pan : pans) {
            auto *widget = pan.widget.data();
            if (!widget) continue;
            if (pan.originalHeight >= 0 && widget->height() != pan.appliedHeight)
                pan.originalHeight = -1;  // KUI has supplied a new size.
            const int limit = qBound(0, top - widget->y(), bandPanHeight);
            if (widget->height() <= limit) continue;
            if (pan.originalHeight < 0) pan.originalHeight = widget->height();
            widget->resize(widget->width(), limit);
            pan.appliedHeight = widget->height();
        }
        if (!expanded) {
            fn->raise();
            row->show();
            row->raise();
        }
        expanded = true;
        placing = false;
    }

    QPointer<QWidget> band, toolbar;
    struct Action { QPointer<QWidget> key, button; };
    std::array<Action, 7> actions;
    struct PanViewport {
        QPointer<QWidget> widget;
        int originalHeight = -1;
        int appliedHeight = -1;
    };
    std::array<PanViewport, 3> pans;
    QRect home;
    int raisedY = 0;
    bool placing = false;
    bool placementPending = false;
};

void attach(QWidget *fn, const QVector<K4FnApp *> &apps, const QString &rowName)
{
    if (!fn || !fn->parentWidget() || fn->findChild<QObject *>(
            QStringLiteral("k4FnExtension"), Qt::FindDirectChildrenOnly)) return;
    auto *layout = qobject_cast<QHBoxLayout *>(fn->layout());
    if (!layout || layout->objectName() != QStringLiteral("horizontalLayout_4") || layout->count() < 7)
        return;
    for (int i = 0; i < 7; ++i) {
        const auto *key = layout->itemAt(i)->widget();
        if (!key || key->objectName() != QStringLiteral("b_FN_%1").arg(i + 1)) return;
    }
    QWidget *parent = fn->parentWidget();
    auto *band = parent->findChild<QWidget *>(QStringLiteral("vFrame_H2_V3_Hx_BAND"), Qt::FindDirectChildrenOnly);
    auto *toolbar = parent->findChild<QWidget *>(QStringLiteral("vFrame_H2_V4_Hx"), Qt::FindDirectChildrenOnly);
    if (band && toolbar)
        new FnRow(fn, band, toolbar, apps, rowName);
}

class FnObserver final : public QObject
{
public:
    explicit FnObserver(const QVector<K4FnApp *> &apps, const QString &rowName = QStringLiteral("k4FnRow"))
        : apps(apps), rowName(rowName)
    {
        QTimer::singleShot(0, this, [this] {
            if (!qobject_cast<QApplication *>(QCoreApplication::instance())) return;
            qApp->installEventFilter(this);
            for (auto *window : QApplication::topLevelWidgets())
                for (auto *fn : window->findChildren<QWidget *>(QLatin1String(fnName))) attach(fn, this->apps, this->rowName);
        });
    }

protected:
    bool eventFilter(QObject *object, QEvent *event) override
    {
        if (event->type() == QEvent::Show && object->objectName() == QLatin1String(fnName))
            attach(qobject_cast<QWidget *>(object), apps, rowName);
        return false;
    }

private:
    QVector<K4FnApp *> apps;
    QString rowName;
};
} // namespace
