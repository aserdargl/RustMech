"""Exercise the operation planner through the real workspace settings."""
import json
from pathlib import Path
import time
import unittest
from unittest.mock import MagicMock, Mock, patch
from openpyxl import load_workbook
from PySide6.QtCore import QModelIndex, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractSpinBox, QLabel, QLineEdit, QPushButton, QStyle, QStyleOptionComboBox, QTableWidget, QWidget,
)

from tests import test_remote_mode_ui as ui
from ui_language import LanguageSelector, turkish


class NewDoeTests(unittest.TestCase):
    setUpClass = classmethod(ui.RemoteModeUiTests.setUpClass.__func__)
    setUp = ui.RemoteModeUiTests.setUp
    tearDown = ui.RemoteModeUiTests.tearDown

    def page(self):
        self.window.doe_button.click()
        page = self.window.doe_page
        self.app.processEvents()
        self.assertIs(page.window(), self.window.doe_window)
        return page

    def assert_matrix_header_aligned(self, page, section):
        heading = section.header_rect()
        header = page.preview.horizontalHeader()
        self.assertEqual(header.mapToGlobal(QPoint()).y(),
                         section.mapToGlobal(heading.topLeft()).y())
        self.assertEqual(header.height(), heading.height())

    def assert_doe_table_headers_aligned(self, page):
        variables_header = page.variations.horizontalHeader()
        matrix_header = page.preview.horizontalHeader()
        self.assertEqual(variables_header.mapToGlobal(QPoint()).y(), matrix_header.mapToGlobal(QPoint()).y())
        self.assertEqual(variables_header.height(), matrix_header.height())

    def test_rename_matrix_from_fixed_and_variable_parameters(self):
        from new_doe_page import DoeRenameDialog
        from new_doe_report import REPORT_NAME
        from window_caption import CAPTION_PROPERTY

        page = self.page()
        self.assertFalse(page.rename.isEnabled())
        for language in ("tr", "en"):
            self.window.language_manager.set_language(language)
            self.app.processEvents()
            self.assertEqual(page.rename.size(), page.window().navigation.buttons.button(0).size())
            self.assertGreaterEqual(page.rename.width(), page.rename.fontMetrics().horizontalAdvance(page.rename.text()) + 16)
        page.operation.setCurrentIndex(page.operation.findData("mechanical"))
        factors = {factor.path[-1]: factor for factor in page.factors}
        structure = factors["structure_name"].fixed
        structure.setCurrentIndex(structure.findData("Gyroid"))
        mesh = factors["local_mesh_size"]
        mesh.variable.setChecked(True)
        mesh.mode.setCurrentIndex(mesh.mode.findData("list"))
        mesh.selection.setText("0.05, 0.1")
        page.create()
        self.assertTrue(page.rename.isEnabled(), page.status.text())
        self.assertEqual(page.sheet.headerData(1, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole), "Name")
        initial_names = page.sheet.names[:]
        page.rename.click()
        dialog, = (item for item in page.findChildren(DoeRenameDialog) if item.isVisible())
        self.assertEqual(dialog.property(CAPTION_PROPERTY).height(), 35)
        dialog.setGeometry(100, 105, 550, 375)
        self.app.processEvents()
        bounds = dialog.geometry()
        fixed = next(label.buddy() for label in dialog.findChildren(QLabel) if label.text() == "Fixed parameters")
        variable = next(label.buddy() for label in dialog.findChildren(QLabel) if label.text() == "Variable parameters")
        mesh_key, type_key = "settings/local_mesh_size", "settings/structure_name"
        self.assertEqual(fixed.findData(mesh_key), -1)
        self.assertEqual(variable.findData(type_key), -1)
        add_fixed, add_variable = (button for button in dialog.findChildren(QPushButton) if button.text() == "Add")
        variable.setCurrentIndex(variable.findData(mesh_key))
        add_variable.click()
        fixed.setCurrentIndex(fixed.findData(type_key))
        add_fixed.click()
        self.assertEqual(dialog.order.item(1).text(), "Type · Gyroid")
        self.assertEqual(dialog.names, ["0.05_Gyroid", "0.1_Gyroid"])
        self.assertTrue(dialog.order.dragEnabled())
        self.app.processEvents()
        self.assertLess(dialog.order.visualItemRect(dialog.order.item(0)).x(),
                        dialog.order.visualItemRect(dialog.order.item(1)).x())
        # Internal drag-and-drop and the keyboard-accessible controls both move model rows.
        self.assertTrue(dialog.order.model().moveRow(QModelIndex(), 1, QModelIndex(), 0))
        expected = ["Gyroid_0.05", "Gyroid_0.1"]
        self.assertEqual(dialog.names, expected)
        self.assertEqual(page.sheet.names, initial_names)
        dialog.confirm.click()
        self.assertEqual([page.sheet.index(i, 1).data() for i in range(2)], expected)

        page.operation.setCurrentIndex(page.operation.findData("fft_solve"))
        page.operation.setCurrentIndex(page.operation.findData("mechanical"))
        page.create()
        self.assertEqual(page.sheet.names, expected)
        cancelled = page.open_rename()
        self.assertEqual(cancelled.geometry(), bounds)
        cancelled.remove_component()
        cancelled.reject()
        self.assertEqual(page.sheet.names, expected)

        def solve(_request, folder, _controller, *, walltime=None):
            job = Mock()
            job.done.return_value = True
            job.result.return_value = str(folder)
            return job

        with patch("doe_studio.results_directory", return_value=Path(self.temp.name)), \
                patch("new_doe_page.launch", side_effect=solve):
            page.start(remote=False)
            self.assertFalse(page.rename.isEnabled())
            for _ in page.rows:
                page.advance()
        with (page.directory / REPORT_NAME).open("rb") as stream:
            workbook = load_workbook(stream, read_only=True)
            try:
                summary = workbook["Sonuçlar"]
                self.assertEqual([summary["B2"].value, summary["B3"].value], expected)
                self.assertEqual([summary["A2"].value, summary["A3"].value], ["EXP-0001", "EXP-0002"])
            finally:
                workbook.close()

    def test_results_selection_and_test_names_reach_the_saved_workbook(self):
        from new_doe_report import REPORT_NAME, REPORT_OPTIONS_NAME, RESULT_OUTPUTS

        page = self.page()
        for operation, outputs in RESULT_OUTPUTS.items():
            page.operation.setCurrentIndex(page.operation.findData(operation))
            self.assertEqual(next(reversed(page.sections)), "Results")
            self.assertEqual(page.selected_outputs(), [output.filename for output in outputs])
        page.operation.setCurrentIndex(page.operation.findData("fft_solve"))
        page.test_prefix.setText("Batch A")
        for name, checkbox in page.result_checks.items():
            checkbox.setChecked(name == "stiffness_mpa.csv")
        page.operation.setCurrentIndex(page.operation.findData("thermal_solve"))
        self.assertEqual(page.test_prefix.text(), "")
        page.operation.setCurrentIndex(page.operation.findData("fft_solve"))
        self.assertEqual(page.test_prefix.text(), "Batch A")
        self.assertEqual(page.selected_outputs(), ["stiffness_mpa.csv"])

        page.apply_button.click()
        name = page.sheet.names[0]
        self.assertTrue(name.startswith("Batch A · FFT · "))
        self.assertTrue(name.endswith(" · EXP-0001"))
        self.assertEqual(page.sheet.index(0, 1).data(), name)

        def solve(_request, folder, _controller, *, walltime=None):
            (folder / "status.json").write_text('{"unselected": 123}', encoding="utf-8")
            (folder / "stiffness_mpa.csv").write_text("MPa,XX\nXX,512.5\n", encoding="utf-8")
            job = Mock()
            job.done.return_value = True
            job.result.return_value = str(folder)
            return job

        with patch("doe_studio.results_directory", return_value=Path(self.temp.name)), \
                patch("new_doe_page.launch", side_effect=solve):
            page.start(remote=False)
            page.advance()
        saved = json.loads((page.directory / REPORT_OPTIONS_NAME).read_text(encoding="utf-8"))
        self.assertEqual(saved, {"outputs": ["stiffness_mpa.csv"], "names": {"EXP-0001": name}})
        with (page.directory / REPORT_NAME).open("rb") as stream:
            workbook = load_workbook(stream, read_only=True)
            try:
                self.assertEqual(workbook.sheetnames, ["Sonuçlar", "Rijitlik Matrisi", "Training Data"])
                self.assertEqual(workbook["Sonuçlar"]["B2"].value, name)
                results = list(workbook["Rijitlik Matrisi"].values)
                self.assertEqual(results[1], ("EXP-0001", name, "stiffness_mpa.csv", "Var", "XX", 512.5))
                self.assertNotIn("result.status.unselected", next(workbook["Training Data"].values))
            finally:
                workbook.close()

    def test_experimental_design_places_active_controls_next_to_the_method_buttons(self):
        page = self.page()
        self.assertTrue(page.loaded)
        self.assertEqual(self.window.doe_button.text(), "Experimental Design")
        self.assertEqual(page.window().windowTitle(), "Experimental Design · RustMech")
        self.assertEqual(page.operation.currentText(), "FFT")
        self.assertIsNone(page.findChild(LanguageSelector))
        self.assertTrue(self.window.language_selector.isVisible())
        self.assertFalse(page.findChildren(QAbstractSpinBox))
        analysis = page.operation
        self.assertEqual([analysis.itemText(index) for index in range(analysis.count())],
                         ["FEM", "FFT", "MPM", "Peridynamics", "Flow (CFD)", "Thermal (CHT)"])
        doe_button, lhs_button, training_button = page.window().navigation.buttons.buttons()
        self.assertEqual(lhs_button.toolTip(), "Latin Hypercube Sampling")
        self.assertEqual(doe_button.size(), lhs_button.size())
        self.assertEqual(doe_button.size(), training_button.size())
        self.assertTrue(doe_button.isChecked())
        self.assertFalse(page.rows)
        content_left = page.window().centralWidget().mapToGlobal(QPoint()).x()
        self.assertGreaterEqual(doe_button.mapToGlobal(QPoint()).x() - content_left, 8)
        self.assertEqual(lhs_button.mapToGlobal(QPoint()).y(), doe_button.mapToGlobal(QPoint()).y())
        self.assertGreater(lhs_button.mapToGlobal(QPoint()).x(), doe_button.mapToGlobal(QPoint()).x())

        page.window().resize(1060, 720)
        self.app.processEvents()
        self.assertEqual(page.window().width(), 1060)
        lhs = self.window.lhs_page
        for button, current in ((doe_button, page), (lhs_button, lhs)):
            button.click()
            self.app.processEvents()
            self.assertTrue(button.isChecked())
            self.assertTrue(current.operation.isVisible())
            self.assertEqual(current.operation.mapToGlobal(QPoint()).y(),
                             training_button.mapToGlobal(QPoint()).y())
            self.assertGreater(current.operation.mapToGlobal(QPoint()).x(),
                               training_button.mapToGlobal(training_button.rect().topRight()).x())
            columns = (current.analysis_settings, current.variations, current.preview)
            self.assertTrue(all(column.isVisible() for column in columns))
            for left, right in zip(columns, columns[1:]):
                self.assertLess(left.mapToGlobal(left.rect().topRight()).x(), right.mapToGlobal(QPoint()).x())
            self.assertEqual(current.window().width(), 1060)
            self.assertGreater(current.analysis_settings.mapToGlobal(QPoint()).y(),
                               current.operation.mapToGlobal(current.operation.rect().bottomLeft()).y())
            self.assert_doe_table_headers_aligned(current)

        training_button.click()
        self.assertTrue(training_button.isChecked())
        self.assertTrue(page.window().training.isVisible())
        self.assertFalse(page.isVisible())
        self.assertFalse(lhs.operation.isVisible())
        doe_button.click()
        self.assertTrue(all(column.isVisible() for column in (page.analysis_settings, page.variations, page.preview)))

    def test_matrix_fits_status_and_names_and_keeps_dragged_widths(self):
        from PySide6.QtWidgets import QHeaderView

        doe = self.page()
        doe.window().resize(1060, 720)
        for index, page in enumerate((doe, self.window.lhs_page)):
            doe.window().navigation.buttons.button(index).click()
            page.create()
            QTest.qWait(60)
            view = page.preview
            header = view.horizontalHeader()
            ready_width = view.columnWidth(0)
            self.assertLess(ready_width, 100)
            self.assertLessEqual(view.columnViewportPosition(1) + view.columnWidth(1), view.viewport().width())

            name = "SpecimenSeries🧪" * 20
            page.sheet.set_names([name] * page.sheet.rowCount())
            page.sheet.set_state(0, "Awaiting results")
            QTest.qWait(60)
            waiting_width = view.columnWidth(0)
            self.assertGreater(waiting_width, ready_width)
            self.assertLessEqual(view.columnViewportPosition(1) + view.columnWidth(1), view.viewport().width())
            self.assertGreater(view.rowHeight(0), view.verticalHeader().defaultSectionSize())
            self.assertEqual(view.itemDelegateForColumn(1).wrapped[0].replace("\u2028", ""), name)
            self.assertEqual(page.sheet.index(0, 1).data(), name)

            self.assertEqual(header.sectionResizeMode(0), QHeaderView.ResizeMode.Interactive)
            self.assertEqual(header.sectionResizeMode(1), QHeaderView.ResizeMode.Interactive)
            handle = QPoint(view.columnWidth(0) - 1, header.height() // 2)
            QTest.mousePress(header.viewport(), Qt.MouseButton.LeftButton, pos=handle)
            QTest.mouseMove(header.viewport(), handle + QPoint(20, 0))
            QTest.mouseRelease(header.viewport(), Qt.MouseButton.LeftButton, pos=handle + QPoint(20, 0))
            resized = view.columnWidth(0)
            self.assertGreater(resized, waiting_width)
            page.sheet.set_state(0, "Ready")
            QTest.qWait(60)
            self.assertEqual(view.columnWidth(0), resized)

    def lhs_page(self):
        self.page().window().navigation.buttons.button(1).click()
        self.app.processEvents()
        return self.window.lhs_page

    def test_method_drafts_and_matrices_are_independent(self):
        from new_doe_page import NewDoePage

        doe = self.page()
        lhs = self.lhs_page()
        for page, bounds in ((doe, (16, 24)), (lhs, (32, 40))):
            page.window().navigation.buttons.button(int(page.sampling)).click()
            grid = next(factor for factor in page.factors if factor.path == ("grid",))
            grid.variable.click()
            self.app.processEvents()
            self.assertTrue(grid.first.isVisible())
            grid.first.setValue(bounds[0])
            grid.last.setValue(bounds[1])
            page.apply_button.click()
            self.assertTrue(page.matrix_current, page.status.text())
        self.assertEqual([row["grid"] for row in doe.rows], [16, 24])
        self.assertEqual(len(lhs.rows), 100)
        self.assertTrue(all(32 <= row["grid"] <= 40 for row in lhs.rows))
        for page in (doe, lhs):
            restored = NewDoePage(self.window, page.preferences, sampling=page.sampling)
            restored.load()
            restored.create()
            self.assertTrue(restored.matrix_current, restored.status.text())
            self.assertEqual(restored.rows, page.rows)

    def test_stl_resolution_shows_automatic_for_legacy_null_and_keeps_manual_values(self):
        doe = self.page()
        lhs = self.lhs_page()
        for page in (doe, lhs):
            page.preferences.setValue(f"{page.preference_prefix}/operationDrafts/mechanical",
                                      json.dumps({"settings/stl_resolution": {"fixed": "null"}}))
            page.operation.setCurrentIndex(page.operation.findData("mechanical"))
            stl = next(factor for factor in page.factors if factor.path == ("settings", "stl_resolution"))
            self.assertEqual(stl.label, "STL Resolution")
            self.assertEqual(stl.fixed.text(), "")
            self.assertEqual(stl.fixed.placeholderText(), "Automatic")
            page.create()
            self.assertTrue(page.matrix_current, page.status.text())
            self.assertIsNone(page.rows[0]["settings"]["stl_resolution"])
            index = page.sheet.index(0, page.sheet.columns.index(stl) + 2)
            self.assertEqual(index.data(), "Automatic")
            stl.fixed.setText("0.125")
            page.create()
            self.assertTrue(page.matrix_current, page.status.text())
            self.assertEqual(page.rows[0]["settings"]["stl_resolution"], 0.125)

    def test_learning_samples_the_selected_operation_and_restores_its_ranges(self):
        doe = self.page()
        page = self.lhs_page()
        self.assertTrue(page.loaded, page.status.text())
        self.assertEqual(page.operation.currentData(), "fft_solve")
        fields = {factor.path: factor for factor in page.factors}
        grid = fields["grid",]
        stiffness = fields["void_ratio",]
        self.assertTrue(fields["settings", "structure_name"].variable.isEnabled())
        self.assertTrue(page.variations.isRowHidden(grid.variation_row))
        grid.variable.click()
        stiffness.variable.click()
        self.app.processEvents()
        self.assertFalse(page.variations.isRowHidden(grid.variation_row))
        self.assertTrue(page.variations.isRowHidden(fields["distribution",].variation_row))
        self.assertTrue(grid.first.isVisible())
        self.assertTrue(grid.last.isVisible())
        self.assertFalse(grid.mode.isVisible())
        page.apply_button.click()
        self.assertFalse(page.matrix_current)
        self.assertIn("upper bound", page.status.text())

        grid.first.setValue(16)
        grid.last.setValue(31)
        stiffness.first.setValue(0.01)
        stiffness.last.setValue(0.09)
        page.lhs_count.setValue(8)
        page.lhs_seed.setValue(37)
        page.apply_button.click()
        self.assertTrue(page.matrix_current, page.status.text())
        self.assertEqual(page.sheet.rowCount(), 8)
        original = [(row["grid"], row["void_ratio"]) for row in page.rows]
        self.assertTrue(all(row["operation"] == "fft_solve" for row in page.rows))
        self.assertTrue(all(type(grid) is int and 16 <= grid <= 31 for grid, _ in original))
        self.assertEqual(sorted(int((value - 0.01) / 0.01) for _, value in original), list(range(8)))
        self.assertFalse(doe.rows)
        self.assertFalse(next(factor for factor in doe.factors if factor.path == ("grid",)).variable.isChecked())

        page.operation.setCurrentIndex(page.operation.findData("mpm_solve"))
        self.assertTrue(page.loaded, page.status.text())
        self.assertFalse(page.rows)
        self.assertFalse(any(factor.path == ("grid",) for factor in page.factors))
        self.assertEqual(page.lhs_count.value(), 100)
        spacing = next(factor for factor in page.factors if factor.path == ("mpm", "grid_mm"))
        spacing.variable.click()
        spacing.first.setValue(0.4)
        spacing.last.setValue(0.8)
        page.lhs_count.setValue(4)
        page.apply_button.click()
        self.assertTrue(page.matrix_current, page.status.text())
        self.assertEqual(len(page.rows), 4)
        self.assertTrue(all(row["operation"] == "mpm_solve" and 0.4 <= row["mpm"]["grid_mm"] <= 0.8
                            for row in page.rows))

        page.operation.setCurrentIndex(page.operation.findData("fft_solve"))
        self.assertEqual((page.lhs_count.value(), page.lhs_seed.value()), (8, 37))
        page.apply_button.click()
        self.assertEqual([(row["grid"], row["void_ratio"]) for row in page.rows], original)

        from new_doe_page import NewDoePage
        restored = NewDoePage(self.window, page.preferences, sampling=True)
        restored.load()
        restored.create()
        self.assertTrue(restored.matrix_current, restored.status.text())
        self.assertEqual([(row["grid"], row["void_ratio"]) for row in restored.rows], original)

    def test_learning_csv_exports_matrix_and_results_by_experiment(self):
        from csv import DictReader
        from new_doe_report import LEARNING_CSV_NAME

        self.page()
        page = self.lhs_page()
        grid = next(factor for factor in page.factors if factor.path == ("grid",))
        grid.variable.click()
        grid.first.setValue(16)
        grid.last.setValue(32)
        page.lhs_count.setValue(3)
        page.apply_button.click()
        self.assertEqual(len(page.rows), 3, page.status.text())
        self.assertFalse(page.export_csv.isEnabled())
        self.assert_matrix_header_aligned(page, page.sections["Structure"])

        def solve(request, folder, _controller, *, walltime=None):
            job = Mock()
            job.done.return_value = True
            index = int(folder.name.split("_")[1])
            if index == 2:
                job.result.side_effect = RuntimeError("Solver failed")
                return job
            output = folder / "output"
            output.mkdir()
            report = {"moduli": {"E_mpa": request["grid"] * 100}, "settings": {"unneeded": True}}
            if index == 3:
                report["shear_mpa"] = 150
            (output / "status.json").write_text(json.dumps(report), encoding="utf-8")
            (output / "stiffness_mpa.csv").write_text(f"MPa,XX\nXX,{index * 500}\n", encoding="utf-8")
            job.result.return_value = str(output)
            return job

        with patch("new_doe_page.launch", side_effect=solve):
            self.select_run_target(page, "local").confirm.click()
            self.assertEqual(page.directory, self.result_folder)
            for _ in range(3):
                page.advance()

        self.assertFalse(page.timer.isActive())
        self.assertTrue(page.export_csv.isEnabled())
        automatic = page.directory / LEARNING_CSV_NAME
        self.assertTrue(automatic.is_file(), page.status.text())
        target = Path(self.temp.name) / "LHS verisi.csv"
        with patch("file_dialog.QFileDialog.getSaveFileName", return_value=(str(target.with_suffix("")), "")):
            page.export_csv.click()
        self.assertEqual(target.read_bytes(), automatic.read_bytes())
        with automatic.open(encoding="utf-8-sig", newline="") as stream:
            records = list(DictReader(stream))
        self.assertEqual([row["Sample"] for row in records], ["EXP-0001", "EXP-0002", "EXP-0003"])
        self.assertEqual([int(row["grid"]) for row in records], [row["grid"] for row in page.rows])
        self.assertEqual([row["Operation"] for row in records], ["fft_solve"] * 3)
        self.assertEqual([row["Status"] for row in records], ["Completed", "Failed", "Completed"])
        self.assertEqual(records[1]["Error"], "Solver failed")
        column = "result.status.moduli.E_mpa"
        self.assertEqual([row[column] for row in records],
                         [str(page.rows[0]["grid"] * 100), "", str(page.rows[2]["grid"] * 100)])
        self.assertEqual([row["result.status.shear_mpa"] for row in records], ["", "", "150"])
        self.assertEqual(json.loads(records[2]["table.stiffness_mpa"]), [["MPa", "XX"], ["XX", 1500]])
        self.assertEqual(records[1]["table.stiffness_mpa"], "")
        page.apply_button.click()
        self.assertFalse(page.export_csv.isEnabled())

    def test_learning_csv_reads_downloaded_truba_results(self):
        from csv import DictReader
        from new_doe_report import LEARNING_CSV_NAME
        from truba_remote import _save_doe_reports

        directory = Path(self.temp.name) / "DeepLearning_test"
        output = directory / "truba" / "output"
        grouped = output / "row_00001"
        separate = directory / "row_00002" / "truba" / "output"
        for folder in (grouped, separate):
            folder.mkdir(parents=True)
            report = {"max_temperature": 310 if folder == grouped else 320}
            (folder / "thermal_summary.json").write_text(json.dumps(report), encoding="utf-8")
        (grouped / "experiment.json").write_text(json.dumps({"state": "Running"}), encoding="utf-8")
        (separate.parent.parent / "experiment.json").write_text(
            json.dumps({"state": "Completed", "results": str(separate)}), encoding="utf-8")
        (directory / "matrix.csv").write_text(
            "Sample,Operation,flow.inlet_speed\nEXP-0001,thermal_solve,0.1\nEXP-0002,thermal_solve,0.2\n",
            encoding="utf-8")
        target = directory / LEARNING_CSV_NAME
        _save_doe_reports({"background": True, "experiment_count": 2}, separate.parent, "downloaded")
        self.assertFalse(target.exists())
        (grouped / "experiment.json").write_text(json.dumps({"state": "Completed"}), encoding="utf-8")
        _save_doe_reports({"experiment_count": 2}, output.parent, "downloaded")
        with target.open(encoding="utf-8-sig", newline="") as stream:
            records = list(DictReader(stream))
        self.assertEqual([row["Status"] for row in records], ["Completed", "Completed"])
        self.assertEqual([row["result.thermal_summary.max_temperature"] for row in records], ["310", "320"])

    def test_input_preview_order_current_values_and_window_geometry(self):
        from concurrent.futures import Future
        from types import SimpleNamespace

        from doe_preview import DoeInputPreview

        page = self.page()
        page.operation.setCurrentIndex(page.operation.findData("mechanical"))
        self.assertEqual(list(page.sections)[:3], ["Standard test", "Structure", "Mesh"])
        for expanded in (True, False):
            page.sections["Standard test"].set_expanded(expanded)
            self.app.processEvents()
            self.assert_doe_table_headers_aligned(page)
        fields = {factor.path[-1]: factor for factor in page.factors}
        fields["cell_size"].fixed.setValue(2.5)
        fields["mesh_resolution"].variable.setChecked(True)
        fields["mesh_resolution"].first.setValue(0.4)
        fields["mesh_resolution"].last.setValue(0.8)
        structure = page.sections["Structure"].findChild(QPushButton, "structurePreviewBtn")
        mesh = page.sections["Mesh"].findChild(QPushButton, "meshPreviewBtn")
        self.assertFalse(structure.autoDefault())
        self.assertFalse(mesh.autoDefault())
        self.assertEqual(structure.size(), mesh.size())
        for name, button in (("Structure", structure), ("Mesh", mesh)):
            section = page.sections[name]
            section.set_expanded(True)
            self.app.processEvents()
            self.assertGreater(button.y(), section.findChild(QTableWidget).geometry().bottom())

        with patch("doe_preview.create_preview_viewport",
                   side_effect=lambda parent: MagicMock(interactor=QWidget(parent))), \
                patch("doe_preview.ThreadPoolExecutor") as pool:
            future = Future()
            future.set_result((SimpleNamespace(n_points=8), "edges", "One element"))
            submit = pool.return_value.submit
            submit.return_value = future
            structure.click()
            structure_window = page.findChild(DoeInputPreview, "structure")
            self.assertTrue(structure_window.isVisible())
            _, request, with_mesh, _ = submit.call_args.args
            self.assertFalse(with_mesh)
            self.assertEqual(request["settings"]["cell_size"], 2.5)
            self.assertEqual(request["settings"]["mesh_resolution"], page.base["settings"]["mesh_resolution"])
            mesh.click()
            mesh_window = page.findChild(DoeInputPreview, "mesh")
            _, request, with_mesh, _ = submit.call_args.args
            self.assertTrue(with_mesh)
            self.assertEqual(request["settings"]["mesh_resolution"], 0.4)
            mesh_window._poll()
            self.assertTrue(mesh_window.plotter.add_mesh.call_args.kwargs["show_edges"])
            self.assertEqual(mesh_window.status.text(), "One element")
            self.assertFalse(page.rows)
            mesh_window.resize(420, 320)
            mesh_window.move(32, 40)
            self.app.processEvents()
            normal_size = mesh_window.size()
            normal_pos = mesh_window.pos()
            mesh_window.showMaximized()
            self.app.processEvents()
            mesh_window.close()

            reopened = page.open_input_preview(True)
            self.app.processEvents()
            self.assertTrue(reopened.isMaximized())
            reopened.showNormal()
            self.app.processEvents()
            self.assertEqual(reopened.size(), normal_size)
            self.assertEqual(reopened.pos(), normal_pos)
            reopened.close()
            structure_window.close()

            resolution = fields["mesh_resolution"]
            resolution.mode.setCurrentIndex(resolution.mode.findData("list"))
            resolution.selection.clear()
            fallback = page.open_input_preview(True)
            self.assertTrue(fallback.isVisible())
            _, request, with_mesh, _ = submit.call_args.args
            self.assertTrue(with_mesh)
            self.assertEqual(request["settings"]["mesh_resolution"], resolution.fixed.value())
            self.assertIn("Using fixed value", fallback.findChild(QLabel, "doePreviewNote").text())
            self.assertTrue(resolution.variable.isChecked())
            page.create()
            self.assertIn("Enter numeric values.", page.status.text())
            fallback.close()
            self.app.processEvents()

            page.operation.setCurrentIndex(page.operation.findData("fft_solve"))
            grid = next(factor for factor in page.factors if factor.path == ("grid",))
            grid.fixed.setValue(48)
            page.sections["FFT Homogenization"].findChild(QPushButton, "meshPreviewBtn").click()
            _, request, with_mesh, _ = submit.call_args.args
            self.assertTrue(with_mesh)
            self.assertEqual(request["grid"], 48)
            page.findChild(DoeInputPreview, "mesh").close()

    def test_numeric_input_commits_on_enter_and_rejects_invalid_bounds(self):
        page = self.page()
        factor = next(factor for factor in page.factors if factor.path == ("settings", "cell_size"))
        self.assertIsInstance(factor.fixed, QLineEdit)
        factor.fixed.selectAll()
        QTest.keyClicks(factor.fixed, "3.125")
        QTest.keyClick(factor.fixed, Qt.Key.Key_Return)
        self.assertEqual(factor.levels_for_matrix(), [3.125])
        self.assertFalse(page.rows)
        factor.variable.setChecked(True)
        factor.mode.setCurrentIndex(factor.mode.findData("list"))
        self.app.processEvents()
        self.assertTrue(factor.selection.isVisible())
        self.assertEqual(factor.selection.size(), factor.mode.size())
        self.assertEqual(factor.selection.mapToGlobal(QPoint()).x(), factor.mode.mapToGlobal(QPoint()).x())
        categorical = next(item for item in page.factors if item.path == ("settings", "structure_family"))
        self.assertEqual(categorical.fixed.size(), factor.fixed.size())
        factor.mode.setCurrentIndex(factor.mode.findData("bounds"))
        self.app.processEvents()
        self.assertEqual(factor.first.size(), factor.fixed.size())
        self.assertEqual(factor.last.size(), factor.fixed.size())
        self.assertIsInstance(factor.first, QLineEdit)
        self.assertIsInstance(factor.last, QLineEdit)
        factor.first.clear()
        QTest.keyClick(factor.first, Qt.Key.Key_Return)
        self.assertEqual(factor.first.value(), 3.125)
        factor.last.selectAll()
        QTest.keyClicks(factor.last, "4.25")
        QTest.keyClick(factor.last, Qt.Key.Key_Return)
        self.assertEqual(factor.levels_for_matrix(), [3.125, 4.25])

    def test_drafts_survive_switching_operations_and_reopening_the_application(self):
        from model import Settings
        from nonlinear_compression import RustMechDialog
        from solver_profiles import SolverProfileStore

        page = self.page()

        def factor(page, name):
            return next(field for field in page.factors if field.path[-1] == name)

        grid = factor(page, "grid")
        grid.fixed.setValue(28)
        grid.variable.setChecked(True)
        grid.first.setValue(20)
        grid.last.setValue(32)
        grid.mode.setCurrentIndex(grid.mode.findData("list"))
        grid.selection.setText("32, 48")
        family = factor(page, "structure_family")
        family.fixed.setCurrentIndex(family.fixed.findData("lattice"))
        family.variable.setChecked(True)
        for choice in family.menu.actions():
            choice.setChecked(True)
        expected_family = family.draft()
        structure = factor(page, "structure_name")
        structure.variable.setChecked(True)
        structure.menu.actions()[-1].setChecked(True)
        expected_structure = structure.draft()
        distribution = factor(page, "distribution")
        distribution.fixed.setText("Local Ubuntu")

        cfd = page.operation.findData("flow_solve")
        page.operation.setCurrentIndex(cfd)
        factor(page, "size").fixed.setValue(9.25)
        page.operation.setCurrentIndex(page.operation.findData("fft_solve"))
        grid = factor(page, "grid")
        self.assertEqual(grid.fixed.value(), 28)
        self.assertEqual((grid.first.value(), grid.last.value()), (20, 32))
        self.assertEqual(grid.levels_for_matrix(), [32, 48])
        self.assertEqual(factor(page, "structure_family").draft(), expected_family)
        self.assertEqual(factor(page, "structure_name").draft(), expected_structure)
        self.assertEqual(factor(page, "distribution").fixed.text(), "Local Ubuntu")
        page.operation.setCurrentIndex(cfd)
        factor(page, "size").fixed.setText("9.75")
        self.window.close()

        with patch.object(RustMechDialog, "start_preview", lambda self: None), patch(
            "nonlinear_compression.create_preview_viewport",
            side_effect=lambda parent, **kwargs: MagicMock(interactor=QWidget(parent)),
        ):
            reopened = RustMechDialog(Settings(), solver_profile_store=SolverProfileStore(self.preferences))
        try:
            reopened.doe_window.open_workspace()
            self.app.processEvents()
            page = reopened.doe_page
            self.assertEqual(page.operation.currentData(), "flow_solve")
            self.assertEqual(factor(page, "size").fixed.value(), 9.75)
            self.assertFalse(page.rows)
            self.assertFalse(page.run.isEnabled())
            page.operation.setCurrentIndex(page.operation.findData("fft_solve"))
            self.assertEqual(factor(page, "grid").levels_for_matrix(), [32, 48])
            self.assertEqual(factor(page, "structure_family").draft(), expected_family)
        finally:
            reopened.close()
            reopened.dispose()

    def test_legacy_integer_specimen_size_exposes_three_decimal_axes(self):
        from new_doe_operations import parameters, snapshot
        base = snapshot(self.window, "flow_solve")
        base["settings"]["size"] = 8
        del base["settings"]["size_x"], base["settings"]["size_y"]
        fields = dict(parameters(base))
        for key in ("size_x", "size_y", "size"):
            value = fields["settings", key]
            self.assertIs(type(value), float)
            self.assertEqual(value, 8.0)

    def test_structure_fields_follow_the_selected_family_and_preserve_hidden_drafts(self):
        for page in (self.page(), self.window.lhs_page):
            with self.subTest(sampling=page.sampling):
                page.operation.setCurrentIndex(page.operation.findData("mechanical"))
                fields = {factor.path: factor for factor in page.factors}
                family_picker = fields["settings", "structure_family"]
                structure = fields["settings", "structure_name"]
                seed = fields["settings", "random_seed"]
                morphology = fields["settings", "tpms_morphology"]
                table = page.sections["Structure"].findChild(QTableWidget)
                self.assertEqual([table.item(row, 1).text() for row in (0, 1)], ["Structure family", "Type"])
                self.assertIs(table.cellWidget(0, 0), family_picker.variable)
                self.assertIs(table.cellWidget(0, 2), family_picker.fixed)
                self.assertIs(table.cellWidget(1, 2), structure.fixed)

                def select(family):
                    family_picker.fixed.setCurrentIndex(family_picker.fixed.findData(family))

                select("porous")
                self.assertFalse(table.isRowHidden(seed.row))
                self.assertFalse(table.isRowHidden(morphology.row))
                seed.variable.setChecked(True)
                seed.first.setValue(123)
                self.assertFalse(page.variations.isRowHidden(seed.variation_row))
                porous_height = table.height()

                select("tpms")
                self.assertTrue(table.isRowHidden(seed.row))
                self.assertFalse(table.isRowHidden(morphology.row))
                self.assertTrue(page.variations.isRowHidden(seed.variation_row))
                self.assertLess(table.height(), porous_height)
                page.create()
                self.assertTrue(page.matrix_current, page.status.text())
                self.assertNotIn(seed, page.sheet.columns)
                self.assertEqual(len(page.rows), 1)

                select("lattice")
                self.assertTrue(table.isRowHidden(morphology.row))
                select("porous")
                self.assertFalse(page.variations.isRowHidden(seed.variation_row))
                self.assertEqual(seed.first.value(), 123)

    def test_each_structure_family_can_sweep_each_outer_axis(self):
        page = self.page()
        for index in range(page.operation.count()):
            page.operation.setCurrentIndex(index)
            self.assertTrue(page.loaded, page.status.text())
            fields = {f.path: f for f in page.factors}
            family_picker = fields["settings", "structure_family"].fixed
            axes = [fields["settings", key] for key in ("size_x", "size_y", "size")]
            lengths = (6, 9, 12)
            fields["settings", "cell_size"].fixed.setValue(3)
            if page.operation.currentData() == "peridynamic_solve":
                fields["options", "resolution"].fixed.setValue(48)
            for axis, length in zip(axes, lengths):
                axis.fixed.setValue(length)
            for family in range(family_picker.count()):
                family_picker.setCurrentIndex(family)
                for direction, axis in enumerate(axes):
                    with self.subTest(operation=page.operation.currentText(),
                                      family=family_picker.currentText(), axis=axis.label):
                        axis.variable.setChecked(True)
                        axis.first.setValue(lengths[direction])
                        axis.last.setValue(lengths[direction] + 3)
                        page.create()
                        self.assertEqual(len(page.rows), 2, page.status.text())
                        for level, row in enumerate(page.rows):
                            expected = list(lengths)
                            expected[direction] += 3 * level
                            self.assertEqual([row["settings"][f.path[-1]] for f in axes], expected)
                            self.assertEqual(row["settings"]["structure_family"], family_picker.currentData())
                        axis.variable.setChecked(False)

    def test_doe_combines_only_compatible_structure_families_and_types(self):
        from structure_library import ALL_STRUCTURES_BY_FAMILY

        page = self.page()
        fields = {factor.path[-1]: factor for factor in page.factors}
        family, structure = fields["structure_family"], fields["structure_name"]
        fixed_type = structure.fixed.currentData()
        family.variable.setChecked(True)
        self.assertFalse(page.variations.isRowHidden(family.variation_row))
        for action in family.menu.actions():
            action.setChecked(True)

        page.create()
        self.assertTrue(page.matrix_current, page.status.text())
        self.assertEqual([(row["settings"]["structure_family"], row["settings"]["structure_name"])
                          for row in page.rows],
                         [("tpms", fixed_type), ("lattice", ALL_STRUCTURES_BY_FAMILY["lattice"][0])])
        self.assertIn(family, page.sheet.columns)

        structure.variable.setChecked(True)
        names = [*ALL_STRUCTURES_BY_FAMILY["tpms"][:2], ALL_STRUCTURES_BY_FAMILY["lattice"][1]]
        for action in structure.menu.actions():
            action.setChecked(action.data() in names)
        page.create()
        self.assertTrue(page.matrix_current, page.status.text())
        self.assertEqual([row["settings"]["structure_name"] for row in page.rows], names)
        next(action for action in structure.menu.actions() if action.data() == names[-1]).setChecked(False)
        page.create()
        self.assertFalse(page.matrix_current)
        self.assertIn("Truss Lattice", page.status.text())

    def test_learning_samples_each_selected_structure(self):
        from collections import Counter
        from structure_library import ALL_STRUCTURES_BY_FAMILY

        page = self.lhs_page()
        fields = {factor.path[-1]: factor for factor in page.factors}
        family = fields["structure_family"]
        family.variable.setChecked(True)
        for action in family.menu.actions():
            action.setChecked(True)
        page.create()
        self.assertTrue(page.matrix_current, page.status.text())
        self.assertEqual(len(page.rows), 2)

        grid = fields["grid"]
        grid.variable.setChecked(True)
        grid.first.setValue(16)
        grid.last.setValue(24)
        page.lhs_count.setValue(9)
        page.create()
        self.assertTrue(page.matrix_current, page.status.text())
        choices = [(row["settings"]["structure_family"], row["settings"]["structure_name"])
                   for row in page.rows]
        self.assertEqual(sorted(Counter(family for family, _ in choices).values()), [9, 9])
        self.assertTrue(all(name in ALL_STRUCTURES_BY_FAMILY[family] for family, name in choices))
        self.assertEqual(sorted(row["grid"] for row in page.rows), sorted(list(range(16, 25)) * 2))
        family.variable.setChecked(False)
        structure = fields["structure_name"]
        structure.variable.setChecked(True)
        names = ALL_STRUCTURES_BY_FAMILY["tpms"][:2]
        for action in structure.menu.actions():
            action.setChecked(action.data() in names)
        page.create()
        self.assertTrue(page.matrix_current, page.status.text())
        self.assertEqual(Counter(row["settings"]["structure_name"] for row in page.rows),
                         {name: 9 for name in names})
        rows = page.rows
        page.create()
        self.assertEqual(page.rows, rows)

    def test_operation_inputs_and_fft_factorial_matrix(self):
        from new_doe_operations import snapshot
        page = self.page()
        selector = page.operation
        selector_width = selector.width()
        option = QStyleOptionComboBox()
        selector.initStyleOption(option)
        text_rect = selector.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                                                    QStyle.SubControl.SC_ComboBoxEditField, selector)
        for i in range(page.operation.count()):
            page.operation.setCurrentIndex(i)
            with self.subTest(op=page.operation.currentText()):
                self.assertEqual(selector.width(), selector_width)
                for title in (selector.currentText(), turkish(selector.currentText())):
                    self.assertLessEqual(selector.fontMetrics().horizontalAdvance(title), text_rect.width())
                self.assertTrue(page.loaded, page.status.text())
                self.assertEqual(page.base, snapshot(self.window, page.operation.currentData()))
                page.create()
                self.assertEqual(len(page.rows), 1, page.status.text())
        page.operation.setCurrentIndex(page.operation.findData("fft_solve"))
        factors = {f.path[-1]: f for f in page.factors}
        grid = factors["grid"]
        grid.variable.setChecked(True)
        grid.first.setValue(16)
        grid.last.setValue(32)
        for axis in ("size_x", "size_y", "size"):
            factors[axis].fixed.setValue(12)
        cell = factors["cell_size"]
        cell.variable.setChecked(True)
        cell.first.setValue(2)
        cell.last.setValue(4)
        page.create()
        self.assertEqual([(r["grid"], r["settings"]["cell_size"]) for r in page.rows],
                         [(g, s) for g in (16, 32) for s in (2, 4)])
        grid.mode.setCurrentIndex(grid.mode.findData("list"))
        self.assertFalse(page.run.isEnabled())
        grid.selection.setText("32, 17, 24")
        page.create()
        self.assertEqual([(r["grid"], r["settings"]["cell_size"]) for r in page.rows],
                         [(g, s) for g in (32, 17, 24) for s in (2, 4)])
        cell.mode.setCurrentIndex(cell.mode.findData("list"))
        cell.selection.setText("1,5; 3,0")
        page.create()
        self.assertEqual([r["settings"]["cell_size"] for r in page.rows], [1.5, 3.0] * 3)
        self.assertTrue(all(r["void_ratio"] == self.window.fft_void_ratio.value() for r in page.rows))
        self.assertFalse(self.window.lhs_page.rows)
        previous_rows = page.rows
        grid.selection.setText("16, 24.5")
        page.apply_button.click()
        self.assertIs(page.rows, previous_rows)
        self.assertFalse(page.run.isEnabled())

    def test_fft_geometry_and_material_controls_are_local_to_doe(self):
        from material_catalog import builtin_materials
        from new_doe_page import VALUE_EDITOR_WIDTH
        from studio_style import CONTROL_HEIGHT, CompactComboBox
        from window_caption import CAPTION_PROPERTY

        page = self.page()
        self.assertEqual(self.window.property(CAPTION_PROPERTY).height(), 35)
        self.assertEqual(page.window().property(CAPTION_PROPERTY).height(), 35)
        fields = {factor.path[-1]: factor for factor in page.factors}
        family_picker = fields["structure_family"].fixed
        structure = fields["structure_name"]
        starting_structure = structure.fixed.currentData()
        family_picker.setCurrentIndex(family_picker.findData("lattice"))
        self.assertNotEqual(structure.fixed.currentData(), starting_structure)
        self.assertEqual(self.window.fft_structure_combo.currentData(), starting_structure)
        family_picker.setCurrentIndex(family_picker.findData("tpms"))

        card = next(entry.card() for entry in builtin_materials() if entry.kind == "solid")
        original = self.window.fft_material_editor.material_settings()
        material = fields["material_card"].fixed
        self.assertIsInstance(material, CompactComboBox)
        self.assertEqual((material.width(), material.height()), (VALUE_EDITOR_WIDTH, CONTROL_HEIGHT))
        index = material.findText(card.name)
        self.assertGreater(index, 0)
        page.inputs.ensureWidgetVisible(material)
        material.showPopup()
        self.app.processEvents()
        option = material.model().index(index, 0)
        material.view().setCurrentIndex(option)
        QTest.keyClick(material.view(), Qt.Key.Key_Return)
        self.assertEqual(material.currentText(), card.name)
        modulus = fields["young_modulus"]
        modulus.variable.setChecked(True)
        modulus.first.setValue(1000)
        modulus.last.setValue(2000)
        page.create()
        self.assertEqual([row["settings"]["young_modulus"] for row in page.rows], [1000, 2000])
        self.assertTrue(all(row["settings"]["material_name"] == card.name for row in page.rows))
        self.assertTrue(all(row["settings"]["material_card"] == card.to_dict() for row in page.rows))
        self.assertEqual(self.window.fft_material_editor.material_settings(), original)
        modulus.variable.setChecked(False)
        page.create()
        self.assertEqual(len(page.rows), 1)
        self.assertEqual(page.rows[0]["settings"]["young_modulus"], modulus.fixed.value())

        for key, length in zip(("size_x", "size_y", "size"), (4, 8, 12)):
            field = fields[key].fixed
            self.assertGreater(field.minimum(), 0)
            self.assertTrue(field.hasAcceptableInput())
            field.setValue(length)
        period = fields["cell_size"]
        period.variable.setChecked(True)
        period.first.setValue(2)
        period.last.setValue(4)
        page.create()
        self.assertEqual(
            [tuple(row["settings"][axis] for axis in ("size_x", "size_y", "size")) for row in page.rows],
            [(4, 8, 12), (4, 8, 12)],
        )

    def test_material_dropdowns_keep_card_and_properties_in_the_experiment(self):
        from material_library import MaterialCard
        from studio_style import CompactComboBox

        page = self.page()
        for operation, path, property_paths in (
            ("mechanical", ("settings", "material_card"), {("settings", "young_modulus"): ("young_modulus", 1e-6)}),
            ("flow_solve", ("flow", "fluid_material_card"), {("flow", "density"): ("density", 1)}),
            ("thermal_solve", ("flow", "fluid_material_card"), {("thermal", "water_cp"): ("heat_capacity", 1)}),
            ("thermal_solve", ("thermal", "solid_material_card"), {("thermal", "solid_cp"): ("heat_capacity", 1)}),
        ):
            with self.subTest(operation=operation, path=path):
                page.operation.setCurrentIndex(page.operation.findData(operation))
                fields = {factor.path: factor for factor in page.factors}
                self.assertIsInstance(fields["settings", "imported_geometry_role"].fixed, CompactComboBox)
                if operation == "mechanical":
                    automatic = fields["settings", "automatic_cores"].fixed
                    self.assertEqual(automatic.currentData(), page.base["settings"]["automatic_cores"])
                    self.assertEqual(automatic.itemText(0), "Automatic")
                    self.assertEqual([automatic.itemData(i) for i in range(automatic.count())], [None, True, False])
                material = fields[path].fixed
                self.assertIsInstance(material, CompactComboBox)
                self.assertGreater(material.count(), 1)
                material.setCurrentIndex(1)
                material.activated.emit(1)
                data = material.currentData()
                values = MaterialCard.from_dict(data).properties
                page.create()
                self.assertTrue(page.matrix_current, page.status.text())
                self.assertEqual(page.rows[0][path[0]][path[1]], data)
                for (group, key), (prop, scale) in property_paths.items():
                    self.assertAlmostEqual(page.rows[0][group][key], values[prop] * scale)

    def test_fft_restores_legacy_json_material_draft(self):
        from material_library import MaterialCard

        page = self.page()
        path = "settings/material_card"
        card = MaterialCard("Imported solid", "solid", dict(young_modulus=123e9, poisson_ratio=0.29))
        page.apply_fft_material(card)
        page.save_draft()
        page.operation.setCurrentIndex(page.operation.findData("mechanical"))
        page._drafts["fft_solve"][path]["fixed"] = json.dumps(card.to_dict())
        page.operation.setCurrentIndex(page.operation.findData("fft_solve"))
        fields = {factor.path[-1]: factor for factor in page.factors}
        self.assertEqual(fields["material_card"].fixed.currentText(), card.name)
        page.create()
        self.assertTrue(page.matrix_current, page.status.text())
        self.assertEqual(page.rows[0]["settings"]["material_card"], card.to_dict())
        self.assertEqual(page.rows[0]["settings"]["young_modulus"], 123000.0)

    def test_apply_replaces_the_matrix_from_the_left_column(self):
        page = self.page()
        fields = {f.path[-1]: f for f in page.factors}
        fields["cell_size"].fixed.setValue(1)
        fields["size_x"].fixed.setValue(6)
        fields["size_y"].fixed.setValue(3)
        cell = fields["size"]
        geometry = page.sections["Structure"]
        structure_apply = geometry.findChild(QPushButton, "structureApplyBtn")
        self.assertFalse(structure_apply.autoDefault())
        self.assertNotIn("Mesh", page.sections)
        fft = page.sections["FFT Homogenization"]
        settings_table = fft.findChild(QTableWidget)
        self.assertEqual(settings_table.rowCount(), 3)
        for row, key in enumerate(("grid", "void_ratio", "distribution")):
            self.assertIs(settings_table.cellWidget(row, 0), fields[key].variable)
            self.assertEqual(settings_table.item(row, 1).text(), fields[key].label)
        self.assertTrue(page.preview.isVisible())
        self.assert_doe_table_headers_aligned(page)
        self.assertEqual(page.inputs.horizontalScrollBar().maximum(), 0)
        self.assertTrue(page.analysis_settings.isVisible())
        self.assertTrue(page.variations.isVisible())
        self.assertEqual(page.operation.toolTip(), "Analysis Type")
        labels = {label.text() for label in page.findChildren(QLabel) if label.isVisible()}
        self.assertTrue(labels.isdisjoint({"Settings", "Analysis", "Variable", "Experiment matrix"}))
        self.assert_matrix_header_aligned(page, geometry)
        operation_bottom = page.operation.mapToGlobal(page.operation.rect().bottomLeft()).y()
        self.assertLess(operation_bottom, geometry.mapToGlobal(QPoint()).y())
        command_row = (page.run_settings, page.run, page.stop, page.open)
        apply_y = page.apply_button.mapTo(page, QPoint()).y()
        self.assertTrue(all(button.mapTo(page, QPoint()).y() == apply_y for button in command_row))
        self.assertEqual(len({(button.width(), button.height()) for button in page.commands}), 1)
        self.assertEqual(page.open.mapTo(page, page.open.rect().bottomRight()).x(),
                         page.preview.mapTo(page, page.preview.rect().bottomRight()).x())
        self.assertEqual(page.preview.mapTo(page, QPoint(0, page.preview.height())).y(), apply_y)
        # A fixed pixel limit depends on the font backend and DPI.
        self.assertLessEqual(page.operation.width(), page.operation.sizeHint().width() + 12)
        self.assertLess(page.operation.width(), page.analysis_settings.width())
        apply_right = page.apply_button.mapTo(page, page.apply_button.rect().bottomRight()).x()
        settings_right = page.analysis_settings.mapTo(page, page.analysis_settings.rect().bottomRight()).x()
        self.assertEqual(apply_right, settings_right)
        self.assertEqual(page.apply_button.mapTo(page, QPoint(0, page.apply_button.height())).y(),
                         page.splitter.mapTo(page, QPoint(0, page.splitter.height())).y())
        self.assertEqual(page.splitter.geometry().bottom(),
                         page.rect().bottom() - page.layout().contentsMargins().bottom())
        self.assertEqual(page.status.text(), "")
        self.assertTrue(cell.fixed.isVisible())
        cell.fixed.setValue(2)
        cell.variable.setChecked(True)
        cell.last.setValue(4)
        self.app.processEvents()
        self.assertTrue(fft.content.isVisible())
        self.assertFalse(cell.fixed.isEnabled())
        self.assertTrue(page.variations.isRowHidden(fields["grid"].variation_row))
        self.assertTrue(page.operation.isVisible())
        self.assertTrue(cell.first.isVisible())
        self.assertFalse(page.variations.isRowHidden(cell.variation_row))
        geometry.setFocus()
        QTest.keyClick(geometry, Qt.Key.Key_Space)
        self.assertFalse(cell.fixed.isVisible())
        self.assertTrue(fft.content.isVisible())
        self.assertFalse(page.rows)
        page.apply_button.click()
        self.assertEqual([row["settings"]["size"] for row in page.rows], [2, 4])
        self.assertTrue(page.run.isEnabled())
        self.app.processEvents()
        self.assertEqual(page.status.text(), "2 experiments ready.")
        self.assertEqual(page.status.mapTo(page, page.status.rect().center()).y(),
                         page.run.mapTo(page, page.run.rect().center()).y())
        self.assertEqual(page.preview.mapTo(page, QPoint(0, page.preview.height())).y(),
                         page.run.mapTo(page, QPoint()).y())
        self.assertEqual(page.splitter.geometry().bottom(),
                         page.rect().bottom() - page.layout().contentsMargins().bottom())
        QTest.keyClick(geometry, Qt.Key.Key_Space)
        self.assertTrue(cell.fixed.isVisible())
        cell.variable.setChecked(False)
        cell.fixed.setValue(5)
        self.assertEqual(page.sheet.rowCount(), 2)
        self.assertFalse(page.run.isEnabled())
        self.assertEqual(page.status.text(), "")
        self.assertTrue(structure_apply.isVisible())
        structure_apply.click()
        self.assertEqual([row["settings"]["size"] for row in page.rows], [5])
        self.assertEqual(page.sheet.rowCount(), 1)
        self.assertTrue(page.run.isEnabled())

    def test_settings_splitter_restores_user_width(self):
        page = self.page()
        sizes = page.splitter.sizes()
        page.splitter.setSizes([sizes[0] + 100, sizes[1] - 100])
        adjusted = page.splitter.sizes()
        self.assertNotEqual(adjusted, sizes)
        self.store.save(page.window())
        page.splitter.setSizes(sizes)
        self.store.restore(page.window())
        self.app.processEvents()
        self.assertEqual(page.splitter.sizes(), adjusted)

    def test_two_peridynamic_runs_save_separate_results(self):
        page = self.page()
        page.operation.setCurrentIndex(page.operation.findData("peridynamic_solve"))
        fields = {f.path[-1]: f for f in page.factors}
        fields["resolution"].fixed.setValue(12)
        fields["cell_size"].fixed.setValue(6)
        increments = next(f for f in page.factors if f.path[-1] == "increments")
        increments.variable.setChecked(True)
        increments.first.setValue(2)
        increments.last.setValue(3)
        page.create()
        self.assertEqual(len(page.rows), 2, page.status.text())
        with patch("doe_studio.results_directory", return_value=Path(self.temp.name)):
            page.start()
            deadline = time.monotonic() + 90
            try:
                while page.timer.isActive() and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(0.05)
                self.assertFalse(page.timer.isActive(), page.status.text())
                for i in (1, 2):
                    record = json.loads((page.directory / f"row_{i:05d}" / "experiment.json").read_text())
                    self.assertEqual(record["state"], "Completed", record.get("error"))
                    self.assertEqual(record["inputs"]["options"]["increments"], i + 1)
                    self.assertTrue(list(Path(record["results"]).glob("*.csv")))
            finally:
                page.cancel()

    def test_failure_continues_and_stop_prevents_the_next_launch(self):
        page = self.page()
        grid = next(f for f in page.factors if f.path == ("grid",))
        grid.variable.setChecked(True)
        grid.mode.setCurrentIndex(grid.mode.findData("list"))
        grid.selection.setText("16, 24, 40")
        page.create()
        names = [f"EXP-{i:04d}" for i in range(1, 4)]
        self.assertEqual([page.sheet.headerData(i, Qt.Orientation.Vertical, Qt.ItemDataRole.DisplayRole)
                          for i in range(3)], names)
        failed, active = Mock(), Mock()
        failed.done.return_value = True
        failed.result.side_effect = RuntimeError("Solver failed")
        with patch("doe_studio.results_directory", return_value=Path(self.temp.name)), \
                patch("new_doe_page.launch", side_effect=[failed, active]) as launch:
            page.start()
            page.advance()
            page.cancel()
        self.assertEqual(launch.call_count, 2)
        active.force_stop.assert_called_once()
        self.assertEqual(page.sheet.states, ["Failed", "Stopped", "Skipped"])
        from csv import DictReader
        with (page.directory / "matrix.csv").open(encoding="utf-8-sig", newline="") as stream:
            self.assertEqual([row["Sample"] for row in DictReader(stream)], names)
        self.assertIn("Solver failed", (page.directory / "row_00001/experiment.json").read_text())

    def select_run_target(self, page, target, batch_size=None):
        from new_doe_page import DoeRunDialog

        page.run.click()
        dialog, = (dialog for dialog in page.findChildren(DoeRunDialog) if dialog.isVisible())
        dialog.target.setCurrentIndex(dialog.target.findData(target))
        if batch_size is not None:
            dialog.batch_size.setValue(batch_size)
        return dialog

    def test_run_asks_for_a_folder_each_time_and_saves_to_the_selected_folder(self):
        from file_dialog import ANALYSIS_RESULTS_FOLDERS
        from new_doe_report import REPORT_NAME
        from result_history import discover_results

        page = self.page()
        page.create()
        root = Path(self.temp.name)
        choices = ["", str(self.result_folder), "", str(self.result_folder)]

        def solve(_request, folder, _controller, *, walltime=None):
            job = Mock()
            job.done.return_value = True
            job.result.return_value = str(folder)
            return job

        with patch("file_dialog.QFileDialog.getExistingDirectory", side_effect=choices) as picker, \
                patch("new_doe_page.launch", side_effect=solve) as launch:
            self.select_run_target(page, "local").confirm.click()
            launch.assert_not_called()
            self.assertIsNone(page.directory)
            self.assertFalse(page.timer.isActive())

            self.select_run_target(page, "local").confirm.click()
            self.assertEqual(page.directory, self.result_folder)
            page.advance()
            first_report = self.result_folder / REPORT_NAME
            original = first_report.read_bytes()

            self.select_run_target(page, "local").confirm.click()
            self.assertEqual(launch.call_count, 1)
            self.assertEqual(page.directory, self.result_folder)

            self.select_run_target(page, "local").confirm.click()
            second = page.directory
            self.assertEqual(second.parent, self.result_folder)
            self.assertEqual(launch.call_args.args[1].parent, second)
            page.advance()
            self.assertTrue((second / "matrix.csv").is_file())
            self.assertTrue((second / REPORT_NAME).is_file())
            self.assertEqual(first_report.read_bytes(), original)
            self.assertEqual(picker.call_count, 4)

        folders = self.preferences.value(ANALYSIS_RESULTS_FOLDERS, [], type=list)
        history = discover_results(root, root / "DoEResults", analysis_folders=map(Path, folders))
        self.assertEqual({item.path for item in history if item.path.name == REPORT_NAME},
                         {first_report, second / REPORT_NAME})

    def test_run_dialog_selects_target_for_the_matrix(self):
        from truba_remote import slurm_script

        page = self.page()
        page.create()
        controller = self.window.remote_controller
        local_folder = Path(self.temp.name) / "Local run"
        local_folder.mkdir()
        with patch("file_dialog.QFileDialog.getExistingDirectory",
                   side_effect=[str(self.result_folder), str(self.result_folder), str(local_folder)]), \
                patch.object(controller, "auth", return_value=None) as auth, \
                patch("new_doe_page.launch") as launch:
            dialog = self.select_run_target(page, "truba_matrix")
            self.assertFalse(dialog.batch_size.isEnabled())
            self.assertTrue(dialog.parallel_experiments.isEnabled())
            self.assertEqual(dialog.parallel_experiments.value(), 1)
            launch.assert_not_called()
            dialog.confirm.click()
            self.assertIsNone(page.directory)
            self.assertIsNone(page.truba_jobs_window)
            self.assertFalse(page.timer.isActive())
            self.assertTrue(page.run.isEnabled())
            launch.assert_not_called()

            auth.return_value = object()
            original_walltime = controller.controls["walltime"].text()
            context, credentials = controller.require_analysis("damask", explicit_target=True, walltime="02:30:00")
            self.assertEqual(credentials, auth.return_value)
            self.assertTrue(context.partition)
            self.assertEqual(context.walltime, "02:30:00")
            script = slurm_script(context, "tester", dict(operation="fft_solve", source_sha256="0" * 64))
            self.assertIn("#SBATCH --time=02:30:00\n", script)
            self.assertEqual(controller.controls["walltime"].text(), original_walltime)
            dialog = self.select_run_target(page, "truba_matrix")
            self.assertTrue(dialog.walltime.isEnabled())
            dialog.walltime.setText("00:00:00")
            self.assertFalse(dialog.confirm.isEnabled())
            dialog.walltime.setText("02:30:00")
            dialog.walltime.setFocus()
            QTest.keyClick(dialog.walltime, Qt.Key.Key_Return)
            self.assertTrue(dialog.isVisible())
            launch.assert_not_called()
            dialog.confirm.click()
            self.assertIs(launch.call_args.args[2], controller)
            self.assertEqual(launch.call_args.args[1], self.result_folder)
            self.assertEqual(launch.call_args.kwargs["walltime"], "02:30:00")
            self.assertTrue(page.truba_jobs_window.isVisible())
            self.assertFalse(controller.requested)
            record = page.directory / "truba" / "remote_job.json"
            record.parent.mkdir()
            record.write_text(json.dumps(dict(job_id="71", state="cancelled")), encoding="utf-8")
            page.cancel()
            self.assertEqual(page.truba_jobs_window.table.item(0, 2).text(), "Cancelled")
            page.truba_jobs_window.close()

            with patch.object(controller, "requested", True):
                self.select_run_target(page, "local").confirm.click()
                self.assertIsNone(launch.call_args.args[2])
                self.assertEqual(page.directory, local_folder)
                self.assertFalse(page.truba_jobs_window.isVisible())
                page.cancel()

    def test_truba_dispatches_whole_matrix_once_and_restores_each_row_state(self):
        page = self.page()
        grid = next(f for f in page.factors if f.path == ("grid",))
        grid.variable.setChecked(True)
        grid.first.setValue(16)
        grid.last.setValue(24)
        page.create()
        root = Path(self.temp.name)
        output = root / "output"
        for i, state in enumerate(("Failed", "Completed"), 1):
            case = output / f"row_{i:05d}"
            case.mkdir(parents=True)
            (case / "experiment.json").write_text(json.dumps(dict(state=state)))
        with patch("doe_studio.results_directory", return_value=root), \
                patch.object(self.controller, "auth", return_value=object()), \
                patch("new_doe_page.launch") as launch:
            job = launch.return_value
            job.done.return_value = False
            dialog = self.select_run_target(page, "truba_matrix")
            dialog.parallel_experiments.setValue(2)
            dialog.confirm.click()
            self.assertEqual(launch.call_args.args[0]["parallel_experiments"], 2)
            jobs = page.truba_jobs_window
            self.assertTrue(jobs.isVisible())
            self.assertEqual(jobs.table.rowCount(), 0)
            job.remote_status.return_value = dict(job_id="71", state="RUNNING · Running experiments 1-2 / 2",
                                                  experiment_index=1, experiment_end=2, local_directory=str(root))
            page.advance()
            self.assertEqual(page.sheet.states, ["Running", "Running"])
            self.assertEqual(jobs.table.item(0, 4).text(), "—")
            job.remote_status.return_value = dict(job_id="71", state="RUNNING", experiment_index=2,
                                                  local_directory=str(root), context={"walltime": "04:30:00"})
            page.advance()
            self.assertEqual(jobs.table.rowCount(), 1)
            self.assertEqual([jobs.table.item(0, col).text() for col in range(3)],
                             ["1–2", "71", "Analysis started and running"])
            self.assertIn("2/2", page.status.text())
            self.assertEqual(page.sheet.states, ["Awaiting results", "Running"])
            jobs.table.selectRow(0)
            self.assertFalse(jobs.results_button.isEnabled())
            job.done.return_value = True
            job.result.return_value = str(output)
            job.remote_status.return_value["state"] = "downloaded"
            page.advance()
            self.assertEqual(jobs.table.rowCount(), 1)
            self.assertEqual(jobs.table.item(0, 2).text(), "Analysis complete · results downloaded")
            self.assertEqual(jobs.table.horizontalHeaderItem(4).text(), "Time limit")
            self.assertEqual(jobs.table.item(0, 4).text(), "04:30:00")
            launch.assert_called_once()
            self.assertEqual(launch.call_args.args[0]["experiment_rows"], page.rows)
            self.assertEqual(page.sheet.states, ["Failed", "Completed"])
            self.assertFalse(page.timer.isActive())
            self.assertTrue(jobs.results_button.isEnabled())
            with patch("new_doe_page.QDesktopServices.openUrl") as open_url:
                jobs.results_button.click()
            open_url.assert_called_once()
            self.assertEqual(Path(open_url.call_args.args[0].toLocalFile()), output)

    def test_separate_jobs_queue_before_completion_and_finish_out_of_order(self):
        page = self.page()
        grid = next(f for f in page.factors if f.path == ("grid",))
        grid.variable.setChecked(True)
        grid.first.setValue(16)
        grid.last.setValue(24)
        page.create()
        root = Path(self.temp.name)
        records = []
        def submit(row, case, controller, *, walltime=None):
            index = row["experiment_index"]
            self.assertIs(controller, self.controller)
            self.assertEqual(walltime, "01:30:00")
            self.assertEqual(row["experiment_count"], 2)
            self.assertNotIn("experiment_rows", row)
            folder = case / "truba"
            folder.mkdir()
            record = dict(request_id=f"request-{index}", job_id=str(70 + index), state="submitted",
                          local_directory=str(folder), context={"walltime": f"0{index}:00:00"})
            (folder / "remote_job.json").write_text(json.dumps(record))
            records.append(record)
            job = Mock()
            job.remote_status.return_value = record
            job.result.return_value = record
            job.done.return_value = True  # Slurm accepted the job; analysis is still queued.
            return job

        with patch("doe_studio.results_directory", return_value=root), \
                patch.object(self.controller, "auth", return_value=object()), \
                patch("new_doe_page.launch", side_effect=submit), \
                patch("new_doe_page.monotonic", return_value=0) as clock:
            dialog = self.select_run_target(page, "truba", 1)
            dialog.walltime.setText("01:30:00")
            dialog.confirm.click()
            jobs = page.truba_jobs_window
            self.assertTrue(jobs.isVisible())
            page.advance()
            jobs.close()
            page.advance()
            self.assertEqual(len(records), 2)
            self.assertTrue(page.timer.isActive())
            self.assertTrue(page.run.isEnabled())
            self.assertTrue(page.apply_button.isEnabled())
            self.assertFalse(jobs.isVisible())
            self.assertEqual(jobs.table.rowCount(), 2)
            self.assertEqual([jobs.table.item(row, 1).text() for row in range(2)], ["71", "72"])
            self.assertEqual([jobs.table.item(row, 4).text() for row in range(2)], ["01:00:00", "02:00:00"])
            page.truba_jobs_button.click()
            self.assertTrue(jobs.isVisible())
            self.assertEqual(page.sheet.states, ["Queued", "Queued"])
            for index, state in enumerate(("RUNNING|None", "downloaded")):
                record = records[index]
                record["state"] = state
                (Path(record["local_directory"]) / "remote_job.json").write_text(json.dumps(record))
            clock.return_value = 3
            page.advance()
            self.assertEqual(page.sheet.states, ["Running", "Completed"])
            self.assertEqual(jobs.table.item(0, 2).text(), "Analysis started and running")
            self.assertEqual(jobs.table.item(1, 2).text(), "Analysis complete · results downloaded")
            records[0]["state"] = "downloaded"
            (Path(records[0]["local_directory"]) / "remote_job.json").write_text(json.dumps(records[0]))
            clock.return_value = 6
            page.advance()
            self.assertFalse(page.timer.isActive())
            for record in records:
                saved = json.loads((Path(record["local_directory"]).parent / "experiment.json").read_text())
                self.assertEqual(saved["slurm_job_id"], record["job_id"])
                self.assertEqual(saved["state"], "Completed")

    def test_second_truba_matrix_can_start_while_first_is_running(self):
        from new_doe_report import REPORT_NAME

        page = self.page()
        grid = next(f for f in page.factors if f.path == ("grid",))
        grid.variable.setChecked(True)
        grid.mode.setCurrentIndex(grid.mode.findData("list"))
        grid.selection.setText("16, 24")
        page.create()
        first, second = Mock(), Mock()
        for job in (first, second):
            job.done.return_value = False
            job.remote_status.return_value = {}

        with patch.object(self.controller, "auth", return_value=object()), \
                patch("new_doe_page.launch", side_effect=[first, second]):
            page.start(remote=True, separate=False)
            first_directory = page.directory
            self.assertFalse(page.run.isEnabled())
            first.remote_status.return_value = dict(job_id="71", state="RUNNING", experiment_index=1)
            page.advance()
            self.assertTrue(page.run.isEnabled())
            self.assertTrue(page.apply_button.isEnabled())

            grid.selection.setText("32, 40")
            page.create()
            page.start(remote=True, separate=False)
            second_directory = page.directory
            self.assertNotEqual(first_directory, second_directory)
            self.assertFalse(page.run.isEnabled())
            second.remote_status.return_value = dict(job_id="72", state="RUNNING", experiment_index=2)
            page.advance()

            output = first_directory / "truba" / "output"
            for i in (1, 2):
                folder = output / f"row_{i:05d}"
                folder.mkdir(parents=True)
                (folder / "experiment.json").write_text(json.dumps(dict(state="Completed")))
            first.done.return_value = True
            first.result.return_value = str(output)
            first.remote_status.return_value.update(state="downloaded", local_directory=str(output.parent))
            page.advance()

            self.assertTrue((first_directory / REPORT_NAME).is_file())
            self.assertFalse((second_directory / REPORT_NAME).exists())
            self.assertEqual(page.sheet.states, ["Awaiting results", "Running"])
            self.assertIn("#72", page.status.text())
            self.assertTrue(page.timer.isActive())
            table = page.truba_jobs_window.table
            self.assertEqual(table.rowCount(), 2)
            self.assertEqual([table.item(row, 1).text() for row in range(2)], ["71", "72"])
            self.assertEqual([table.item(row, 3).text() for row in range(2)],
                             [first_directory.name, second_directory.name])
            page.cancel()
            first.force_stop.assert_not_called()
            second.force_stop.assert_called_once()
            self.assertFalse(page.timer.isActive())

    def test_truba_chains_pairs_by_default_and_includes_the_final_single_experiment(self):
        page = self.page()
        self.assertEqual(page.run_options("fft_solve")[1], 2)
        grid = next(f for f in page.factors if f.path == ("grid",))
        grid.variable.setChecked(True)
        grid.mode.setCurrentIndex(grid.mode.findData("list"))
        grid.selection.setText("16, 24, 32, 40, 48")
        page.create()
        root = Path(self.temp.name)
        records = []

        def submit(request, case, controller, *, walltime=None):
            first = request["experiment_index"]
            self.assertEqual(request["experiment_count"], 5)
            expected_predecessor = {1: None, 3: "71", 5: "73"}
            self.assertEqual(request.get("predecessor_job_id"), expected_predecessor[first])
            if first in (1, 3):
                self.assertEqual([row["grid"] for row in request["experiment_rows"]],
                                 [16, 24] if first == 1 else [32, 40])
            else:
                self.assertEqual(first, 5)
                self.assertEqual(request["grid"], 48)
                self.assertNotIn("experiment_rows", request)
            folder = case / "truba"
            folder.mkdir()
            record = dict(request_id=str(first), job_id=str(70 + first), state="submitted",
                          local_directory=str(folder))
            (folder / "remote_job.json").write_text(json.dumps(record), encoding="utf-8")
            records.append(record)
            job = Mock()
            job.remote_status.return_value = record
            job.result.return_value = record
            job.done.return_value = True
            return job

        with patch("doe_studio.results_directory", return_value=root), \
                patch.object(self.controller, "auth", return_value=object()), \
                patch("new_doe_page.launch", side_effect=submit), \
                patch("new_doe_page.monotonic", return_value=0) as clock:
            self.select_run_target(page, "truba").confirm.click()
            page.advance()
            page.advance()
            page.advance()
            self.assertEqual(len(records), 3)
            jobs = page.truba_jobs_window
            table = jobs.table
            self.assertEqual([table.item(row, 0).text() for row in range(3)], ["1–2", "3–4", "5"])
            self.assertEqual(page.sheet.states, ["Queued"] * 5)
            for record, states in zip(records[:2], (("Failed", "Completed"), ("Completed", "Completed")), strict=True):
                outputs = Path(record["local_directory"]) / "output"
                for i, state in enumerate(states, 1):
                    folder = outputs / f"row_{i:05d}"
                    folder.mkdir(parents=True)
                    (folder / "experiment.json").write_text(json.dumps(dict(state=state)), encoding="utf-8")
                    if state == "Completed":
                        value = 100 * int(record["request_id"]) + i
                        (folder / "stiffness_mpa.csv").write_text(f"MPa,XX\nXX,{value}\n", encoding="utf-8")
            for record in records:
                record["state"] = "downloaded"
                (Path(record["local_directory"]) / "remote_job.json").write_text(json.dumps(record), encoding="utf-8")
            (Path(records[-1]["local_directory"]) / "output").mkdir()
            clock.return_value = 3
            page.advance()
            self.assertEqual(page.sheet.states, ["Failed"] + ["Completed"] * 4)
            self.assertEqual(page.latest_run.failures, 1)
            self.assertFalse(page.timer.isActive())
            for i, job_id in enumerate(("71", "71", "73", "73", "75"), 1):
                record = json.loads((page.directory / f"row_{i:05d}" / "experiment.json").read_text(encoding="utf-8"))
                self.assertEqual(record["slurm_job_id"], job_id)
            from new_doe_report import REPORT_NAME
            with (page.directory / REPORT_NAME).open("rb") as stream:
                workbook = load_workbook(stream, read_only=True)
                try:
                    header, *overview = workbook["Sonuçlar"].values
                    _, *stiffness = workbook["Rijitlik Matrisi"].values
                finally:
                    workbook.close()
            self.assertEqual([row[0] for row in overview], [f"EXP-{i:04d}" for i in range(1, 6)])
            self.assertEqual([row[header.index("grid")] for row in overview], [16, 24, 32, 40, 48])
            self.assertEqual(overview[0][header.index("Durum")], "Failed")
            self.assertEqual(stiffness[0][3], "Sonuç yok")
            self.assertEqual([row[-2:] for row in stiffness[1:4]], [("XX", 102), ("XX", 301), ("XX", 302)])
            self.assertFalse(jobs.results_button.isEnabled())
            for row in (1, 2, 0):
                table.selectRow(row)
                output = Path(records[row]["local_directory"]) / "output"
                self.assertTrue(jobs.results_button.isEnabled())
                with patch("new_doe_page.QDesktopServices.openUrl") as open_url:
                    jobs.results_button.click()
                open_url.assert_called_once()
                self.assertEqual(Path(open_url.call_args.args[0].toLocalFile()), output)
            table.clearSelection()
            self.assertFalse(jobs.results_button.isEnabled())

    def test_truba_chain_stops_submitting_when_a_predecessor_is_unconfirmed(self):
        page = self.page()
        grid = next(f for f in page.factors if f.path == ("grid",))
        grid.variable.setChecked(True)
        grid.mode.setCurrentIndex(grid.mode.findData("list"))
        grid.selection.setText("16, 24, 32")
        page.create()
        job = Mock()
        job.remote_status.return_value = {}
        job.done.return_value = True
        job.result.side_effect = RuntimeError("Submission was not confirmed.")
        with patch("doe_studio.results_directory", return_value=Path(self.temp.name)), \
                patch.object(self.controller, "auth", return_value=object()), \
                patch("new_doe_page.launch", return_value=job) as launch:
            page.start(remote=True)
            page.advance()
            page.advance()
        launch.assert_called_once()
        self.assertEqual(page.sheet.states, ["Failed", "Failed", "Skipped"])
        self.assertFalse(page.timer.isActive())

    def test_run_settings_are_saved_per_analysis_and_restore_window_bounds(self):
        from new_doe_page import DoeRunDialog, NewDoePage
        from window_icon import square_window_icon

        page = self.page()
        page.preferences.setValue("doe/pairTrubaExperiments/fft_solve", False)
        with patch("new_doe_page.launch") as launch:
            page.run_settings.click()
            dialog, = page.findChildren(DoeRunDialog)
            self.assertEqual(dialog.batch_size.value(), 1)
            self.assertFalse(dialog.batch_size.isEnabled())
            self.assertFalse(page.run_settings.icon().isNull())
            self.assertEqual(dialog.windowIcon().cacheKey(), square_window_icon(page.run_settings.icon()).cacheKey())
            self.assertEqual(dialog.rustmechCaption.height(), 35)
            dialog.target.setCurrentIndex(dialog.target.findData("truba"))
            dialog.walltime.setText("03:15:00")
            dialog.batch_size.lineEdit().selectAll()
            QTest.keyClicks(dialog.batch_size.lineEdit(), "3")
            QTest.keyClick(dialog.batch_size.lineEdit(), Qt.Key.Key_Return)
            self.assertEqual(dialog.batch_size.value(), 3)
            self.assertTrue(dialog.isVisible())
            dialog.resize(430, 220)
            dialog.move(45, 55)
            self.app.processEvents()
            expected = dialog.geometry()
            dialog.showMaximized()
            self.app.processEvents()
            dialog.confirm.click()
            launch.assert_not_called()

        self.assertEqual(page.run_options("flow_solve"), ("local", 2))
        dialog = page.open_run_options()
        self.assertTrue(dialog.isMaximized())
        self.assertEqual(dialog.walltime.text(), "03:15:00")
        dialog.showNormal()
        self.app.processEvents()
        self.assertEqual(dialog.geometry(), expected)
        dialog.batch_size.setValue(4)
        dialog.reject()
        reopened = NewDoePage(None, page.preferences)
        try:
            self.assertEqual(reopened.run_options("fft_solve"), ("truba", 3))
        finally:
            reopened.deleteLater()

    def test_truba_jobs_window_restores_normal_bounds_and_maximized_state(self):
        from new_doe_page import DoeTrubaJobsWindow
        from window_state import show_restored_window

        owner = self.page().window()
        first = DoeTrubaJobsWindow(owner)
        show_restored_window(first)
        self.app.processEvents()
        first.resize(540, 310)
        first.move(45, 55)
        self.app.processEvents()
        expected = first.geometry()
        self.assertEqual(first.rustmechCaption.height(), 35)
        first.showMaximized()
        self.app.processEvents()
        first.close()

        reopened = DoeTrubaJobsWindow(owner)
        show_restored_window(reopened)
        self.app.processEvents()
        self.assertTrue(reopened.isMaximized())
        reopened.showNormal()
        self.app.processEvents()
        self.assertEqual(reopened.geometry(), expected)
        reopened.close()

    def test_truba_uses_selected_operation_and_downloads_into_the_row(self):
        from new_doe_operations import OPERATIONS, launch, snapshot
        from remote_operations import OPERATIONS as capabilities
        from truba_remote import run_remote_operation, submit_remote_analysis

        directory = Path(self.temp.name) / "row_00001"
        controller = Mock()
        controller.require_analysis.return_value = ("context", "auth")
        with patch("analysis_process.AnalysisProcess") as worker:
            for op in OPERATIONS.values():
                with self.subTest(operation=op):
                    request = snapshot(self.window, op)
                    if op == "mechanical":
                        request["settings"]["solver_backend"] = "kratos"
                    launch(request, directory, controller)
                    self.assertEqual(controller.require_analysis.call_args.args[0], capabilities[op])
                    self.assertTrue(controller.require_analysis.call_args.kwargs["explicit_target"])
                    worker.assert_called_with(run_remote_operation, request, "context", remote_auth="auth",
                                              remote_options={"directory": directory / "truba"})
                    row = dict(request, experiment_index=1, experiment_count=2)
                    launch(row, directory, controller)
                    worker.assert_called_with(submit_remote_analysis, row, "context", remote_auth="auth",
                                              remote_options={"directory": directory / "truba"})
