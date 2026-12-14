// Fixture only. A second application that has never seen the FT8/FT4 API.
#include <QtGui/QGenericPlugin>
#include <QtWidgets/QPushButton>
#include "../fnapp.h"

class ExamplePlugin final : public QGenericPlugin, public K4FnApp
{
    Q_OBJECT
    Q_INTERFACES(K4FnApp)
    Q_PLUGIN_METADATA(IID QGenericPluginFactoryInterface_iid FILE "exampleapp.json")
public:
    QObject *create(const QString &, const QString &) override { return nullptr; }
    QWidget *createButton(QWidget *, QWidget *row, QWidget *, int slot) override
    {
        if (slot != 0) return nullptr;
        auto *button = new QPushButton("Sample", row);
        button->setObjectName("k4ExampleAction");
        return button;
    }
};

#include "exampleapp.moc"
