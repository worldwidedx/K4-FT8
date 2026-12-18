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
    ActionButton(const QString &label, QWidget *factoryKey, QWidget *parent)
        : QPushButton(label, parent), factoryKey(factoryKey)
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
        painter.drawText(rect(), alignment, text());
    }

private:
    QPointer<QWidget> factoryKey;
};

class Ft8Action final : public ActionButton
{
public:
    Ft8Action(QWidget *tray, QWidget *row, QWidget *factoryKey)
        : ActionButton(QStringLiteral("FT8/FT4"), factoryKey, row),
          fn(tray), firstKey(factoryKey)
    {
        setObjectName(QStringLiteral("k4Ft8Button"));
        fn->window()->installEventFilter(this);
        connect(this, &QPushButton::clicked, this, &Ft8Action::openPage);
    }

    ~Ft8Action() override { delete page.data(); }

private:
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

    void openPage()
    {
        if (!isVisible() || !fn || !fn->isVisible() || !firstKey) return;
        QWidget *window = fn->window();
        if (!page) {
            // Give the page its own native surface above the live OpenGL meters and
            // waterfall. A child painted into KUI's backing store can show both through it.
            back = new ActionButton(QStringLiteral("Back"), firstKey, nullptr);
            back->setObjectName(QStringLiteral("k4Ft8Back"));
            back->setFixedSize(qMax(113,firstKey->width()),54);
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
        page->openReceiverFromFn();
    }

    QPointer<ReceivePage> page;
    QPointer<QWidget> fn, firstKey;
    QPushButton *back = nullptr;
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
