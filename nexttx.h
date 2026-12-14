#pragma once

#include <QtWidgets/QGridLayout>
#include <QtWidgets/QHBoxLayout>
#include <QtWidgets/QPushButton>
#include <functional>

// Shares the history area and the existing footer. The caller owns the
// proposed reply and the sequence. Opening or dismissing changes neither.
class NextTxPicker final : public QWidget
{
public:
    NextTxPicker(QWidget *parent,const QString &prefix) : QWidget(parent)
    {
        setObjectName(prefix+"NextPicker");
        setSizePolicy(QSizePolicy::Ignored,QSizePolicy::Ignored);
        auto *grid=new QGridLayout(this);
        grid->setContentsMargins(0,0,0,0);
        grid->setSpacing(5);
        const QStringList ids={"Grid","Report","Roger","Rrr","Rr73","73"};
        for (int i=0;i<6;++i) {
            auto *key=new QPushButton(this);
            key->setAutoDefault(false);
            key->setObjectName(prefix+"Pick"+ids.at(i));
            key->setSizePolicy(QSizePolicy::Expanding,QSizePolicy::Expanding);
            key->setFocusPolicy(Qt::NoFocus);
            grid->addWidget(key,i/3,i%3);
            keys[i]=key;
            connect(key,&QPushButton::clicked,this,[this,i] {
                if (!opened || tails.value(i).isEmpty()) return;
                const auto value=tails.at(i);
                dismiss();
                if (onPick) onPick(value);
            });
        }
        auto button=[parent](const QString &name,const QString &label) {
            auto *key=new QPushButton(label,parent);
            key->setObjectName(name);
            key->setMinimumSize(94,36);
            key->setAutoDefault(false);
            key->hide();
            return key;
        };
        launch=button(prefix+"NextTx","Next TX");
        cancel=button(prefix+"PickCancel","Cancel");
        automatic=button(prefix+"PickAuto","Auto");
        connect(launch,&QPushButton::clicked,this,[this] {
            if (available) showChoices(true);
        });
        connect(cancel,&QPushButton::clicked,this,[this] { dismiss(); });
        connect(automatic,&QPushButton::clicked,this,[this] {
            if (!opened) return;
            dismiss();
            if (onPick) onPick({});
        });
        hide();
    }
    void addControls(QHBoxLayout *bar)
    {
        for (auto *key : {launch,cancel,automatic}) bar->addWidget(key);
    }
    void sync(bool enabled,const QString &grid,const QString &report,const QString &selectedTail)
    {
        available=enabled;
        if (!enabled) dismiss();
        launch->setVisible(enabled && !opened);
        if (!enabled) return;
        const QStringList values={grid.left(4),report,report.isEmpty()?QString():"R"+report,"RRR","RR73","73"};
        if (values==tails && selectedTail==highlighted) return;
        tails=values;
        highlighted=selectedTail;
        for (int i=0;i<6;++i) {
            const QString v=values.at(i);
            keys[i]->setText(i==0 ? "Grid" : v.isEmpty() ? (i==1 ? "Report" : "R-report") : v);
            keys[i]->setEnabled(!v.isEmpty());
            const bool selected=!v.isEmpty() && selectedTail==v;
            keys[i]->setStyleSheet(QString(
                "QPushButton{font:bold 20px sans-serif;padding:0px;color:white;border-radius:4px;")+
                (selected ? "background:#16526c;border:2px solid #80d6ff;}"
                          : "background:#213849;border:1px solid #567383;}")+
                "QPushButton:pressed{background:#3b6c8a;}"
                "QPushButton:disabled{color:#82919b;background:#1c2933;}");
        }
    }
    void dismiss() { if (opened) showChoices(false); }
    bool isOpen() const { return opened; }
    std::function<void(bool)> onOpen;
    std::function<void(const QString &)> onPick;

private:
    void showChoices(bool open)
    {
        opened=open;
        setVisible(open);
        launch->setVisible(available && !open);
        cancel->setVisible(open);
        automatic->setVisible(open);
        if (onOpen) onOpen(open);
    }
    bool opened=false,available=false;
    QStringList tails;
    QString highlighted;
    QPushButton *launch,*cancel,*automatic,*keys[6];
};
