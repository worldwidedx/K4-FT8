#pragma once

#include "logbookclient.h"
#include <QtCore/QDateTime>
#include <QtCore/QJsonArray>
#include <QtGui/QHideEvent>
#include <QtGui/QShowEvent>
#include <QtWidgets/QHeaderView>
#include <QtWidgets/QLabel>
#include <QtWidgets/QPushButton>
#include <QtWidgets/QTableWidget>
#include <QtWidgets/QVBoxLayout>

// Keep the logbook and its confirmation on the same native surface as Setup.
class Ft8LogbookPage final : public QWidget
{
public:
    explicit Ft8LogbookPage(QWidget *parent) : QWidget(parent)
    {
        setObjectName("k4LogbookPage");
        auto *layout = new QVBoxLayout(this);
        layout->setContentsMargins(0,0,0,0);
        layout->setSpacing(8);
        auto *top = new QHBoxLayout;
        counts = label("k4LogCounts");
        counts->setStyleSheet("font:bold 18px sans-serif;");
        top->addWidget(counts,1);
        prev = button("Prev","k4LogPrev");
        next = button("Next","k4LogNext");
        page = new QLabel("1 / 1",this);
        page->setObjectName("k4LogPage");
        page->setFixedWidth(116);
        page->setAlignment(Qt::AlignCenter);
        top->addWidget(prev);
        top->addWidget(page);
        top->addWidget(next);
        layout->addLayout(top);

        table = new QTableWidget(0,7,this);
        table->setObjectName("k4LogRows");
        table->setHorizontalHeaderLabels({"Start (UTC)","Call","Grid","Band","Mode","Sent","Rcvd"});
        table->setEditTriggers(QAbstractItemView::NoEditTriggers);
        table->setSelectionMode(QAbstractItemView::NoSelection);
        table->setFocusPolicy(Qt::NoFocus);
        table->setAlternatingRowColors(true);
        table->setShowGrid(false);
        table->setWordWrap(false);
        table->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
        table->setVerticalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
        table->verticalHeader()->hide();
        table->verticalHeader()->setSectionResizeMode(QHeaderView::Fixed);
        table->horizontalHeader()->setSectionResizeMode(QHeaderView::Fixed);
        table->horizontalHeader()->setSectionResizeMode(1,QHeaderView::Stretch);
        table->setColumnWidth(0,210);
        table->setColumnWidth(2,94);
        table->setColumnWidth(3,72);
        table->setColumnWidth(4,68);
        table->setColumnWidth(5,62);
        table->setColumnWidth(6,62);
        table->viewport()->installEventFilter(this);
        layout->addWidget(table,1);

        usb = label("k4LogUsb");
        layout->addWidget(usb);
        status = label("k4LogStatus");
        status->setWordWrap(true);
        status->setFixedHeight(50);
        layout->addWidget(status);

        auto *actions = new QHBoxLayout;
        exportNew = button("Export New","k4LogExportNew");
        exportAll = button("Export All","k4LogExportAll");
        clear = button("Clear Log","k4LogClear");
        clear->setStyleSheet("QPushButton:enabled {color:#ffb69a;border-color:#935646;}");
        confirm = button("Clear Log","k4LogConfirm");
        confirm->setStyleSheet("background:#8e382c;border-color:#f39379;color:white;");
        keep = button("Keep Log","k4LogKeep");
        keep->setStyleSheet("background:#22536c;border-color:#79dccc;");
        // A second tap at the Clear Log position can only cancel deletion.
        actions->addWidget(exportNew,1);
        actions->addWidget(exportAll,1);
        actions->addWidget(confirm,1);
        actions->addSpacing(44);
        actions->addWidget(clear,1);
        actions->addWidget(keep,1);
        layout->addLayout(actions);

        connect(prev,&QPushButton::clicked,this,[this] { load(offset-pageSize); });
        connect(next,&QPushButton::clicked,this,[this] { load(offset+pageSize); });
        connect(exportNew,&QPushButton::clicked,this,[this] { exportLog("new"); });
        connect(exportAll,&QPushButton::clicked,this,[this] { exportLog("all"); });
        connect(clear,&QPushButton::clicked,this,[this] {
            // Freeze the displayed counts and revision until the operator decides.
            cancelRefresh();
            confirming = true;
            confirm->setText(QString("Delete %1").arg(contacts(total)));
            controls();
            keep->setFocus();
            message(QString("Permanently clear %1 from the K4?\n%2")
                .arg(contacts(total), pending ? QString("%1 unexported. Export first to keep a copy.").arg(pending)
                                            : QString("All exported. Copies on USB will be kept.")),true);
        });
        connect(keep,&QPushButton::clicked,this,[this] {
            confirming = false;
            load(offset);
        });
        connect(confirm,&QPushButton::clicked,this,[this] {
            if (confirming) submit({{"op","clear"},{"revision",revision}}, "Clearing the log…");
        });
        connect(&poll,&QTimer::timeout,this,[this] {
            if (!busy && !confirming && !loading) load(offset,true);
        });
        controls();
    }

protected:
    void showEvent(QShowEvent *event) override
    {
        QWidget::showEvent(event);
        poll.start(2000);
        if (!busy) load(0);
    }

    void hideEvent(QHideEvent *event) override
    {
        poll.stop();
        cancelRefresh();
        confirming = false;
        controls();
        QWidget::hideEvent(event);
    }

    bool eventFilter(QObject *object,QEvent *event) override
    {
        if (event->type()==QEvent::Resize && object==table->viewport())
            table->verticalHeader()->setDefaultSectionSize(table->viewport()->height()/pageSize);
        return QWidget::eventFilter(object,event);
    }

private:
    static constexpr int pageSize = 6;

    QLabel *label(const char *id)
    {
        auto *l = new QLabel(this);
        l->setObjectName(id);
        l->setTextFormat(Qt::PlainText);
        l->setSizePolicy(QSizePolicy::Ignored,QSizePolicy::Preferred);
        return l;
    }

    QPushButton *button(const QString &text,const char *id)
    {
        auto *key = new QPushButton(text,this);
        key->setObjectName(id);
        key->setMinimumHeight(48);
        key->setMinimumWidth(90);
        return key;
    }

    static QString contacts(int n)
    {
        return n==1 ? QString("1 QSO") : QString("%1 QSOs").arg(n);
    }

    void controls()
    {
        const bool active = valid && !busy && !confirming;
        prev->setEnabled(active && offset>0);
        next->setEnabled(active && offset+pageSize<total);
        exportNew->setEnabled(active && !token.isEmpty() && pending>0);
        exportAll->setEnabled(active && !token.isEmpty() && total>0);
        clear->setEnabled(active && !revision.isEmpty() && total>0);
        for (auto *action : {exportNew,exportAll,clear}) action->setVisible(!confirming);
        confirm->setVisible(confirming);
        keep->setVisible(confirming);
    }

    void message(const QString &text,bool warning=false)
    {
        status->setStyleSheet(warning ? "color:#ffb69a;" : "color:#b9d7ea;");
        status->setText(text);
    }

    void display(const QJsonArray &rows)
    {
        if (rows==shown) return;
        shown = rows;
        table->setRowCount(rows.size());
        for (int row=0; row<rows.size(); ++row) {
            const auto item = rows.at(row).toObject();
            const auto time = QDateTime::fromSecsSinceEpoch(qint64(item.value("start_utc").toDouble()),Qt::UTC);
            const QStringList values{time.toString("yyyy-MM-dd HH:mm:ss"),item.value("call").toString(),
                item.value("grid").toString(),item.value("band").toString(),item.value("mode").toString(),
                item.value("sent").toString(),item.value("received").toString()};
            for (int col=0; col<values.size(); ++col) {
                auto *cell = new QTableWidgetItem(values.at(col));
                cell->setTextAlignment(Qt::AlignCenter);
                table->setItem(row,col,cell);
            }
        }
    }

    void cancelRefresh()
    {
        // A slow background poll must not overwrite a page change, a clear
        // confirmation, or the receipt from an export.
        ++generation;
        loading = false;
    }

    void load(int start,bool background=false)
    {
        const int request = ++generation;
        loading = true;
        if (!background) {
            valid = false;
            controls();
            if (receipt.isEmpty()) message("Reading logbook…");
        }
        Ft8LogbookClient::request(this,{{"op","list"},{"offset",start}},[this,start,request](const QJsonObject &reply) {
            if (request!=generation) return;
            loading = false;
            valid = reply.value("ok").toBool();
            if (!valid) {
                counts->setText("Logbook unavailable");
                page->clear();
                usb->clear();
                display({});
                message(reply.value("text").toString(),true);
                controls();
                return;
            }
            total = reply.value("total").toInt();
            pending = reply.value("new").toInt();
            if (start>0 && start>=total) {
                load(0);
                return;
            }
            offset = start;
            revision = reply.value("revision").toString();
            const auto drive = reply.value("usb").toObject();
            token = drive.value("ready").toBool() ? drive.value("token").toString() : QString();
            // Never carry an old "safe to remove" notice to a replacement
            // drive or an export now in progress on the other display.
            if (!exportedDrive.isEmpty() && exportedDrive!=token) {
                receipt.clear();
                exportedDrive.clear();
            }
            counts->setText(QString("%1    ·    %2 unexported").arg(contacts(total)).arg(pending));
            page->setText(QString("%1 / %2").arg(1+offset/pageSize).arg(qMax(1,(total+pageSize-1)/pageSize)));
            display(reply.value("rows").toArray());
            usb->setStyleSheet(token.isEmpty() ? "color:#b5c9d5;" : "color:#78dfbc;");
            usb->setText(drive.value("text").toString());
            if (!receipt.isEmpty()) message(receipt,failed);
            else if (!total) message("Completed FT8 and FT4 contacts will appear here.");
            else message("Save new contacts or the entire log to USB as an ADIF file.");
            controls();
        });
    }

    void exportLog(const QString &scope)
    {
        submit({{"op","export"},{"scope",scope},{"token",token}}, "Writing ADIF… Keep the USB drive connected.");
    }

    void submit(const QJsonObject &body,const QString &progress)
    {
        if (!valid || busy) return;
        cancelRefresh();
        busy = true;
        confirming = false;
        receipt.clear();
        exportedDrive.clear();
        controls();
        message(progress);
        Ft8LogbookClient::request(this,body,[this](const QJsonObject &reply) {
            busy = false;
            failed = !reply.value("ok").toBool();
            receipt = reply.value("text").toString();
            if (!failed && reply.contains("filename")) {
                exportedDrive = token;
                receipt = QString("%1 saved to %2\n%3").arg(contacts(reply.value("count").toInt()),
                           reply.value("filename").toString(),receipt);
            }
            message(receipt,failed);
            if (isVisible()) load(offset);
        });
    }

    QTableWidget *table;
    QLabel *counts, *page, *usb, *status;
    QPushButton *prev, *next, *exportNew, *exportAll, *clear, *keep, *confirm;
    QTimer poll;
    QJsonArray shown;
    int total=0, pending=0, offset=0, generation=0;
    bool valid=false, loading=false, confirming=false, busy=false, failed=false;
    QString token, revision, receipt, exportedDrive;
};
