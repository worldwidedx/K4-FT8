#include <QtCore/QVariant>
#include <QtGui/QGenericPlugin>
#include <QtWidgets/QPushButton>
#include <QtWidgets/QStylePainter>
#include <QtWidgets/QStyleOptionButton>
#include "fnrow.h"
#include "receivepage.h"

namespace {
class ActionButton : public QPushButton
{
public:
    ActionButton(const QString &label, QWidget *factoryKey, QWidget *parent,
                 const QString &holdLabel = {})
        : QPushButton(label, parent), factoryKey(factoryKey), holdLabel(holdLabel)
    {
        setFont(factoryKey->font());
        setStyleSheet(factoryKey->styleSheet());
    }

protected:
    void paintEvent(QPaintEvent *event) override
    {
        if (!factoryKey) {
            QPushButton::paintEvent(event);
            return;
        }
        // KUI paints the button face first, then draws the tap label with its own font.
        QStyleOptionButton face;
        initStyleOption(&face);
        face.text.clear();
        QStylePainter painter(this);
        painter.drawControl(QStyle::CE_PushButton, face);
        painter.setRenderHint(QPainter::Antialiasing);
        painter.setPen(factoryKey->property("actionColor").value<QColor>());
        QFont actionFont = factoryKey->property("actionFont").value<QFont>();
        // The factory label inherits its weight from the button it is painted on.
        actionFont.setWeight(actionFont.resolve(factoryKey->font()).weight());
        if (QFontMetrics(actionFont).horizontalAdvance(text())>width()-6) {
            const int px=QFontInfo(actionFont).pixelSize();
            actionFont.setPixelSize(qMax(12,px*(width()-6)/QFontMetrics(actionFont).horizontalAdvance(text())));
        }
        painter.setFont(actionFont);
        const int alignment = Qt::AlignCenter | Qt::TextSingleLine | Qt::TextDontClip;
        if (holdLabel.isEmpty()) {
            painter.drawText(rect(), alignment, text());
        } else {
            painter.drawText(QRect(0, 2, width(), height()/2), alignment, text());
            painter.setPen(QColor(255, 196, 0));
            painter.drawText(QRect(0, height()/2-2, width(), height()/2), alignment, holdLabel);
        }
    }

private:
    QPointer<QWidget> factoryKey;
    QString holdLabel;
};

class Ft8Action final : public ActionButton
{
public:
    Ft8Action(QWidget *tray, QWidget *row, QWidget *factoryKey)
        : ActionButton(QStringLiteral("FT8/FT4"), factoryKey, row, QStringLiteral("SETUP")),
          fn(tray), firstKey(factoryKey)
    {
        setObjectName(QStringLiteral("k4Ft8Button"));
        fn->window()->installEventFilter(this);
        holdTimer.setSingleShot(true);
        holdTimer.setInterval(600);
        connect(this, &QPushButton::pressed, this, [this] {
            usedHold = false;
            holdTimer.start();
        });
        connect(this, &QPushButton::released, &holdTimer, &QTimer::stop);
        connect(&holdTimer, &QTimer::timeout, this, [this] {
            if (!isDown() || !isVisible()) return;
            usedHold = true;
            openPage(true);
        });
        connect(this, &QPushButton::clicked, this, [this] {
            if (!usedHold) openPage(false);
        });
    }

    ~Ft8Action() override { delete page.data(); }

private:
    void hideEvent(QHideEvent *event) override
    {
        // Dismissing the tray must not close the receiver or its TX control socket.
        holdTimer.stop();
        ActionButton::hideEvent(event);
    }

    bool eventFilter(QObject *object, QEvent *event) override
    {
        if (page && fn && object == fn->window()) {
            if (event->type() == QEvent::Hide) page->hide();
            if (event->type() == QEvent::Resize || event->type() == QEvent::Move) positionPage();
        }
        return ActionButton::eventFilter(object, event);
    }

    void positionPage()
    {
        QWidget *panel = fn->window();
        page->setGeometry(QRect(panel->mapToGlobal(QPoint()), panel->size()));
    }

    void openPage(bool setup)
    {
        if (!isVisible() || !fn || !fn->isVisible() || !firstKey) return;
        QWidget *window = fn->window();
        if (!page) {
            // Give the page its own native surface above the live OpenGL meters and
            // waterfall. A child painted into KUI's backing store can show both through it.
            back = new ActionButton(QStringLiteral("Back"), firstKey, nullptr);
            back->setObjectName(QStringLiteral("k4Ft8Back"));
            back->setFixedSize(firstKey->size());
            page = new ReceivePage(window, back);
            connect(back, &QPushButton::clicked, this, [this] {
                page->hide();
                fn->window()->activateWindow();
                if (!fn->isVisible()) {
                    auto *toggle=fn->window()->findChild<QAbstractButton *>(QStringLiteral("b_FN"));
                    if (toggle && toggle->isEnabled()) toggle->click();
                }
                setFocus(Qt::OtherFocusReason);
            });
        }
        positionPage();
        page->show();
        page->raise();
        page->activateWindow();
        back->setFocus(Qt::OtherFocusReason);
        if (setup) page->openSetupFromFn();
        else page->openReceiverFromFn();
    }

    QPointer<ReceivePage> page;
    QPointer<QWidget> fn, firstKey;
    QPushButton *back = nullptr;
    QTimer holdTimer;
    bool usedHold = false;
};
} // namespace

class Ft8Plugin final : public QGenericPlugin, public K4FnApp
{
    Q_OBJECT
    Q_INTERFACES(K4FnApp)
    Q_PLUGIN_METADATA(IID QGenericPluginFactoryInterface_iid FILE "ft8plugin.json")
public:
    QObject *create(const QString &key, const QString &) override
    {
        if (key.compare(QStringLiteral("k4ft8"), Qt::CaseInsensitive) != 0) return nullptr;
        // The one-boot trial can still load FT8 directly without a row host.
        return new FnObserver({this}, QStringLiteral("k4Ft8Row"));
    }

    QWidget *createButton(QWidget *fn, QWidget *row, QWidget *factoryKey, int) override
    {
        return new Ft8Action(fn, row, factoryKey);
    }
};

#include "ft8.moc"
