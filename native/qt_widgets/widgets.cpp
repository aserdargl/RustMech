#include "ui_application_settings.h"
#include "ui_mechanic_shell.h"
#include "ui_startup_workspace.h"

// The host owns the parent widget. Qt owns every control built by setupUi.
extern "C" Q_DECL_EXPORT const char *rustmech_widgets_qt_version_v1()
{
    return QT_VERSION_STR;
}

extern "C" Q_DECL_EXPORT QWidget *rustmech_create_mechanic_shell(QWidget *parent)
{
    auto *form = new QWidget(parent);
    Ui::MechanicShell ui;
    ui.setupUi(form);
    return form;
}

extern "C" Q_DECL_EXPORT QWidget *rustmech_create_application_settings(QWidget *parent)
{
    auto *form = new QWidget(parent);
    Ui::ApplicationSettingsForm ui;
    ui.setupUi(form);
    return form;
}

extern "C" Q_DECL_EXPORT QWidget *rustmech_create_startup_workspace(QWidget *parent)
{
    auto *form = new QWidget(parent);
    Ui::StartupWorkspaceForm ui;
    ui.setupUi(form);
    return form;
}
