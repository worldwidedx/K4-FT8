#pragma once

#include <QtCore/QtPlugin>
#include <QtWidgets/QWidget>

// Implement on the generic plugin object. The host owns row geometry and
// passes the matching factory key as a style/size reference. Return a new
// child of row, or nullptr to decline the slot on this display.
class K4FnApp
{
public:
    virtual ~K4FnApp() = default;
    virtual QWidget *createButton(QWidget *fn, QWidget *row, QWidget *factoryKey, int slot) = 0;
};

Q_DECLARE_INTERFACE(K4FnApp, "K4.FnRow.App/1.0")
