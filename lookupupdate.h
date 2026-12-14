#pragma once

#include "logbookclient.h"
#include <QtCore/QDate>
#include <QtWidgets/QLabel>
#include <QtWidgets/QPushButton>
#include <QtWidgets/QVBoxLayout>

// Keep the RX table usable while deciding. Never present an update over
// Setup, the exchange controls, or a transmission in progress.
class Ft8LookupUpdate final : public QWidget
{
public:
    explicit Ft8LookupUpdate(QWidget *page) : QWidget(page)
    {
        setObjectName("k4LookupUpdate");
        setAttribute(Qt::WA_StyledBackground);
        setStyleSheet("#k4LookupUpdate {background:#162d3d;border:1px solid #38647e;border-radius:4px;}"
                      "#k4LookupUpdate QPushButton {background:#233b50;color:white;border:1px solid #7191a3;"
                      "border-radius:4px;font:bold 16px sans-serif; padding:4px 14px;}"
                      "#k4LookupUpdate #k4LookupInstall {background:#196056;border-color:#77dfbf;}");
        auto *line=new QHBoxLayout(this);
        line->setContentsMargins(12,4,6,4);
        text=new QLabel(this);
        text->setObjectName("k4LookupMessage");
        text->setTextFormat(Qt::PlainText);
        text->setSizePolicy(QSizePolicy::Ignored,QSizePolicy::Preferred);
        line->addWidget(text,1);
        later=new QPushButton("Later",this);
        later->setObjectName("k4LookupLater");
        install=new QPushButton("Download",this);
        install->setObjectName("k4LookupInstall");
        for (auto *b : {later,install}) { b->setMinimumSize(112,44); line->addWidget(b); }
        connect(later,&QPushButton::clicked,this,[this] {
            if (!version.isEmpty())
                Ft8LogbookClient::request(this,{{"op","station_later"},{"version",version}},[](const QJsonObject &){});
            stop();
        });
        connect(install,&QPushButton::clicked,this,[this] { download(); });
        guard.setInterval(250);
        connect(&guard,&QTimer::timeout,this,[this] { updateVisibility(); });
        hide();
    }

    void start()
    {
        stop();
        auto *layout=qobject_cast<QVBoxLayout *>(parentWidget()->layout());
        if (!layout) return;
        if (layout->indexOf(this)<0) layout->insertWidget(1,this);
        const auto request=serial;
        QTimer::singleShot(150,this,[this,request] {
            if (serial!=request || inSetup()) return;
            Ft8LogbookClient::request(this,{{"op","station_check"}},[this,request](const QJsonObject &reply) {
                if (serial!=request || !reply.value("ok").toBool() || !reply.value("available").toBool()) return;
                const QString offered=reply.value("version").toString();
                const QDate date=QDate::fromString(offered,"yyyyMMdd");
                if (!date.isValid() || offered<=reply.value("current").toString()) return;
                version=offered;
                text->setText("WSJT-X has a newer ALLCALL7 list ("+date.toString("d MMM yyyy")+"). Download it?");
                install->show(); later->setText("Later"); later->show();
                guard.start(); updateVisibility();
            });
        });
    }

    void stop()
    {
        ++serial;
        guard.stop();
        version.clear();
        hide();
    }

private:
    bool inSetup() const
    {
        auto *setup=parentWidget()->findChild<QWidget *>("k4PracticeSetup");
        return setup && setup->isVisible();
    }
    void updateVisibility()
    {
        auto *tx=parentWidget()->findChild<QPushButton *>("k4Ft8TxEnable");
        auto *panel=parentWidget()->findChild<QWidget *>("k4Ft8LiveExchange");
        setVisible(!inSetup() && tx && !tx->isChecked() && (!panel || !panel->isVisible()));
    }
    void download()
    {
        if (version.isEmpty()) return;
        const auto request=serial;
        text->setText("Downloading and checking ALLCALL7…");
        install->hide(); later->hide();
        Ft8LogbookClient::request(this,{{"op","station_update"},{"version",version}},
            [this,request](const QJsonObject &reply) {
                if (serial!=request) return;
                version.clear();
                const bool ok=reply.value("ok").toBool();
                text->setText(ok ? "ALLCALL7 updated. The new callsign list is active."
                                 : "ALLCALL7 update not confirmed. Check again when FT8/FT4 opens.");
                later->setText("Close"); later->show();
                if (ok) QTimer::singleShot(5000,this,[this,request] { if (serial==request) stop(); });
            });
    }
    int serial=0;
    QString version;
    QLabel *text;
    QPushButton *install,*later;
    QTimer guard;
};
