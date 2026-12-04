"""Keep tpt-fem's material and workspace preferences independent of Model."""
from unittest.mock import Mock, patch

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QDialog, QVBoxLayout

from model import Settings, load_material
from tpt_fem_tests import run_remote_test, run_test
from tpt_fem_workspace import TptFemWorkspace
from window_state import WindowStateStore


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication([])


def test_material_draft_is_restored_and_used_for_both_targets(app, tmp_path):
    preferences = QSettings(str(tmp_path / 'workspace.ini'), QSettings.Format.IniFormat)
    model = Settings(material_name='Model material', young_modulus=1000., poisson_ratio=.25,
                     bottom_platen_friction_coeff=.08, top_platen_friction_coeff=.38)
    panel = TptFemWorkspace(None, lambda: model, preferences=preferences)
    panel.mode.setCurrentIndex(panel.mode.findData('platens'))
    editor = panel.material_editor
    assert editor.material_settings().young_modulus == 1000.
    editor.edit_button.setChecked(True)
    editor.name.setText('Independent test material')
    editor.stress_unit.setCurrentText('GPa')
    editor.controls['young_modulus'].setValue(2.5)
    editor.controls['poisson_ratio'].setValue(.33)
    panel.travel.setValue(.02)
    preferences.sync()

    reopened = TptFemWorkspace(None, lambda: model, preferences=preferences)
    reopened.mode.setCurrentIndex(reopened.mode.findData('platens'))
    assert reopened.material_editor.stress_unit.currentText() == 'GPa'
    assert reopened.travel.value() == .02
    controller = reopened.remote_controller = Mock()
    controller.require_analysis.return_value = ('context', 'auth')

    with patch('tpt_fem_workspace.choose_analysis_results_folder', return_value=tmp_path), \
            patch('tpt_fem_workspace.AnalysisProcess') as process:
        reopened.run()
        target, settings, options, _ = process.call_args.args
        assert target is run_test
        assert settings.material_name == 'Independent test material'
        assert (options.young_mpa, options.poisson, options.travel_mm) == (2500., .33, .02)
        assert (settings.bottom_platen_friction_coeff, settings.top_platen_friction_coeff) == (.08, .38)
        reopened.timer.stop()
        reopened.job = None
        reopened.target.setCurrentIndex(reopened.target.findData(True))
        reopened.run()
        assert process.call_args.args == (run_remote_test, settings, options, 'context')
        assert process.call_args.kwargs['remote_auth'] == 'auth'
        assert model.material_name == 'Model material'
        reopened.timer.stop()
    panel.deleteLater()
    reopened.deleteLater()


def test_elastic_material_can_be_saved_and_sidebar_width_is_restored(app, tmp_path):
    preferences = QSettings(str(tmp_path / 'workspace.ini'), QSettings.Format.IniFormat)
    window = QDialog()
    window.setObjectName('TptFemTestWindow')
    panel = TptFemWorkspace(window, lambda: Settings(), preferences=preferences)
    QVBoxLayout(window).addWidget(panel)
    window.resize(1100, 700)
    panel.mode.setCurrentIndex(panel.mode.findData('platens'))
    window.show()
    app.processEvents()
    editor = panel.material_editor
    assert editor.save_button.isVisible()
    assert panel.run_button.isVisible()
    assert panel.run_button.size() == panel.stop_button.size() == panel.open_button.size()
    path = tmp_path / 'elastic.json'
    with patch('material_editor.QFileDialog.getSaveFileName', return_value=(str(path), 'JSON')):
        editor.save_button.click()
    assert load_material(path)['material_model'] == 'linear_elastic'

    store = WindowStateStore(app, preferences)
    try:
        panel.splitter.setSizes([390, 600])
        widths = panel.splitter.sizes()
        store.save(window)
        panel.splitter.setSizes([300, 690])
        store.restore(window)
        assert panel.splitter.sizes() == widths
    finally:
        app.removeEventFilter(store)
        store.deleteLater()
        window.close()
