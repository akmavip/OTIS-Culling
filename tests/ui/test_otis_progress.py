from io import BytesIO
from pathlib import Path

from PIL import Image
from PySide6.QtCore import Qt

from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.desktop.live_lanes import LiveLanePanel
from otis_culling.engine import PhotoAnalysis


def photo(name, issues=(), group=None, *, pixels=None):
    # The progress page receives prepared PNGs and must work without the originals.
    path = Path('missing-source') / (name + '.jpg')
    return PhotoAnalysis(
        PhotoAsset(name, path, path.parent, path.name),
        PhotoDecision(name, issues=set(issues), group_id=group),
        thumbnail_png=pixels, status='OK',
    )


def test_recent_strips_show_real_frames_and_group_counts(qtbot):
    panel = LiveLanePanel()
    qtbot.addWidget(panel)
    panel.start('one', 1)
    data = BytesIO()
    Image.new('RGB', (40, 60), 'red').save(data, format='PNG')
    frames = [photo('one', ['BLUR', 'BLUR_SUSPECTED_GLOBAL', 'DUPLICATE'], 'g1', pixels=data.getvalue()),
              photo('two', ['EYES_CLOSED', 'DUPLICATE'], 'g1')]
    panel.load_results(frames, run_id='one', generation=1)
    blur, eyes, duplicate = (panel.strips[code] for code in ('BLUR', 'EYES_CLOSED', 'DUPLICATE'))
    assert blur.count_label.text() == eyes.count_label.text() == '1 ảnh'
    assert duplicate.count_label.text() == '1 nhóm · 2 ảnh'
    assert duplicate.buttons[0].badge.text() == '2'
    assert 'one.jpg' in blur.buttons[0].accessibleName()
    assert not blur.buttons[0].icon().isNull()
    assert eyes.buttons[0].icon().isNull()
    assert panel.current_file.text() == 'two.jpg'
    opened = []
    panel.openRequested.connect(opened.append)
    blur.buttons[0].click()
    assert opened == ['one']
    assert panel.hover_photo('one')
    assert panel.preview_label.pixmap().toImage().pixelColor(0, 0).red() == 255
    panel.select_lane('EYES_CLOSED')
    assert blur.isHidden() and not eyes.isHidden()
    assert panel.current_file.text() == 'two.jpg'
    assert panel.preview_label.pixmap().isNull()


def test_lane_window_and_more_control_use_only_current_run(qtbot):
    panel = LiveLanePanel(max_recent_records=16)
    qtbot.addWidget(panel)
    panel.start('first', 1)
    panel.load_results((photo(str(i), ['BLUR']) for i in range(24)), run_id='first', generation=1)
    strip = panel.strips['BLUR']
    assert strip.count_label.text() == '16 ảnh'
    assert [button.asset_id for button in strip.buttons] == [str(i) for i in range(16, 24)]
    assert strip.more.text() == '+8'
    strip.more.click()
    assert panel.selected_lane == 'BLUR'
    assert panel.photo_list.currentItem().data(Qt.ItemDataRole.UserRole) == '8'
    panel.start('second', 2)
    assert not panel.push(photo('old', ['EYES_CLOSED']), run_id='first', generation=1)
    assert strip.empty.isVisibleTo(panel)
    assert strip.count_label.text() == '0 ảnh'
    assert panel.current_file.text() == ''
    assert panel.visible_asset_ids() == ()


def test_stage_values_follow_worker_events_and_reset_between_runs(qtbot, tmp_path):
    from otis_culling.app import MainWindow
    from otis_culling.workflows.events import RunPhase

    window = MainWindow(data_dir=tmp_path / 'state')
    qtbot.addWidget(window)
    panel = window.live_lanes
    panel.start('run', 1)
    window.live_progress.phase(RunPhase.ANALYZING, total=9)
    window._analysis_progress(4, 9)
    window._render_live_updates()
    assert panel.stage_values['analyze'].text() == '4 / 9'
    assert panel.stage_values['group'].text() == 'Chờ'
    window._analysis_progress(9, 9)
    assert panel.stage_values['group'].text() == 'Đang dựng'
    assert window.progress_bar.value() < 100
    panel.start('another-run', 2)
    assert all(label.text() == '—' for label in panel.stage_values.values())
    window.close()


def test_fusion_paints_dark_progress_viewports_and_readable_filenames(qapp, qtbot, tmp_path):
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QScrollArea
    from otis_culling.app import MainWindow

    previous_style = qapp.style().objectName()
    previous_palette = qapp.palette()
    try:
        qapp.setStyle('Fusion')
        light = qapp.style().standardPalette()
        light.setColor(QPalette.ColorRole.Window, QColor('#efefef'))
        light.setColor(QPalette.ColorRole.Base, QColor('#ffffff'))
        qapp.setPalette(light)
        window = MainWindow(data_dir=tmp_path / 'state')
        qtbot.addWidget(window)
        window.resize(1366, 768)
        panel = window.live_lanes
        panel.start('dark-surface', 1)
        panel.push(photo('recent-frame', ['BLUR']), run_id='dark-surface', generation=1)
        window.show()
        panel.show()
        qtbot.waitUntil(lambda: panel.isVisible() and window.gallery_frame.isHidden())
        scroll = next(area for area in panel.findChildren(QScrollArea)
                      if area.widget().isAncestorOf(panel.preview_label))
        strip = panel.strips['BLUR']
        # Grab the painted viewports, including their scrollable content widgets.
        for viewport in (scroll.viewport(), strip.scroll.viewport(), panel.photo_list.viewport()):
            image = viewport.grab().toImage()
            assert image.width() > 24 and image.height() > 24
            background = image.pixelColor(image.width() - 12, image.height() - 9)
            assert max(background.getRgb()[:3]) < 65, background.name()
        row = panel.photo_list.visualItemRect(panel.photo_list.item(0))
        filename = panel.photo_list.viewport().grab(row).toImage()
        assert any(filename.pixelColor(x, y).lightness() > 160
                   for y in range(filename.height()) for x in range(filename.width()))
        assert panel.photo_list.font().family() == 'Segoe UI'
        window.close()
    finally:
        if previous_style and previous_style.lower() != 'fusion':
            qapp.setStyle(previous_style)
        qapp.setPalette(previous_palette)
