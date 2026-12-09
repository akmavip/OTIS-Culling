"""Review a scene by named representative, variant and corresponding body region."""
from __future__ import annotations

from copy import deepcopy
from io import BytesIO
from threading import Event
from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QComboBox,QDialog,QHBoxLayout,QLabel,QListWidget,QPushButton,QVBoxLayout)
from PIL import Image

from ..core import visible_override
from ..culling.scenes import KEY, has_deliverable_source, relation_label
from ..core import needs_review
from .issue_presentation import comparison_status_text, manual_choice_text


def _name(r):
    return r.quality_evidence.get(KEY,{}).get('display_name', r.asset.path.name)


def _people(record):
    found = {}
    faces = record.face_evidence.get('face_observations', [])
    for i,p in enumerate(record.quality_evidence.get('variant_observation', {}).get('people', [])):
        face_index = p.get('face_index')
        f = faces[face_index] if isinstance(face_index,int) and 0 <= face_index < len(faces) else {}
        key = f.get('scene_person_id') or f'{record.asset.asset_id}/{i}'
        found[key] = p,f
    return found


def _crop(record, person, region):
    if region == 'frame':
        return (0,0,1,1)
    entry = _people(record).get(person)
    if not entry:
        return None
    p, f = entry
    if region == 'face':
        return f.get('face_region')
    if region == 'body':
        return p.get('region')
    side = region.split('_')[0]
    box = p.get('hands', {}).get(side, {}).get('region')
    if box:
        x,y,w,h = box
        return [max(0,x-w*.2),max(0,y-h*.2),w*1.4,h*1.4]
    wrist = p.get('wrists', {}).get(side)
    if wrist:
        w,h = record.quality_evidence['variant_observation']['size']
        radius = p['shoulder_px']*.55
        return [max(0,wrist[0]-radius/w),max(0,wrist[1]-radius/h),2*radius/w,2*radius/h]
    return None


class _Images(QObject):
    ready = Signal(int, int, bytes)


class _CropJob(QRunnable):
    def __init__(self, record, box, result, generation, side, cancelled):
        super().__init__()
        self.record,self.box,self.result,self.generation,self.side = record,box,result,generation,side
        self.cancelled = cancelled

    def run(self):
        if self.cancelled.is_set():
            return
        from ..workflows.reclassification_evidence import verified_source_preview
        from ..models.variant_landmarks import _source_rgb
        from ..analysis import load_rgb, RAW_EXTENSIONS
        def decode(_):
            path = self.record.asset.path
            rgb = (_source_rgb(self.record,load_rgb(path,640)) if path.suffix.lower() in RAW_EXTENSIONS else load_rgb(path,0))
            image = Image.fromarray(rgb)
            x,y,w,h = self.box
            width,height = image.size
            tile = image.crop((int(x*width),int(y*height),min(width,round((x+w)*width)),min(height,round((y+h)*height))))
            tile.thumbnail((580,480),Image.Resampling.LANCZOS)
            buf = BytesIO()
            tile.save(buf, 'PNG')
            return buf.getvalue()
        try:
            ok, png = verified_source_preview(self.record,decode,should_cancel=self.cancelled.is_set)
        except Exception:
            ok,png=False,None
        self.result.ready.emit(self.generation,self.side,(png or b'') if ok else b'')


class SceneReviewDialog(QDialog):
    def __init__(self, records, *, group_id, current_records, on_representative,
                 on_set_decision, on_undo, on_redo, initial_asset_id=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle('So ảnh cùng cảnh')
        self.resize(940,690)
        self.current_records = current_records
        self.group_id = group_id
        self.members = {r.asset.asset_id:r for r in records if r.decision.group_id==group_id}
        self.anchor = initial_asset_id if initial_asset_id in self.members else next(iter(self.members))
        self.set_id = self.members[self.anchor].quality_evidence[KEY].get("set_id")
        self.on_representative = on_representative
        self.generation = 0
        self._preview_key = None
        self.cancelled = Event()
        self.finished.connect(lambda _:self.cancelled.set())
        self.results = _Images()
        self.results.ready.connect(self._crop_ready)
        layout = QVBoxLayout(self)
        self.scene_picker = QComboBox()
        self.scene_picker.setAccessibleName("Chọn nhóm ảnh để so")
        layout.addWidget(self.scene_picker)
        self.scene_picker.activated.connect(self._switch_scene)
        self.summary = QLabel(); layout.addWidget(self.summary)
        row = QHBoxLayout(); layout.addLayout(row)
        self.list = QListWidget(); self.list.setMinimumWidth(240); row.addWidget(self.list,1)
        compare = QVBoxLayout(); row.addLayout(compare,2)
        self.partner = QComboBox(); self.partner.setAccessibleName('Ảnh để so cùng'); compare.addWidget(self.partner)
        options = QHBoxLayout(); compare.addLayout(options)
        self.person=QComboBox(); self.person.setAccessibleName('Người trong cảnh'); options.addWidget(self.person)
        self.region=QComboBox(); self.region.setAccessibleName('Vùng để so'); options.addWidget(self.region)
        for label,key in [('Toàn ảnh','frame'),('Thân','body'),('Mặt','face'),('Tay trái','left_hand'),('Tay phải','right_hand')]:
            self.region.addItem(label,key)
        self.full=QPushButton('Xem crop từ file gốc'); options.addWidget(self.full)
        images=QHBoxLayout(); compare.addLayout(images)
        self.photos=[]; self.names=[]
        for _ in range(2):
            col=QVBoxLayout(); images.addLayout(col,1)
            label=QLabel(); label.setWordWrap(True); col.addWidget(label); self.names.append(label)
            label.setTextFormat(Qt.TextFormat.PlainText)
            pic=QLabel(); pic.setMinimumSize(120,160); pic.setAlignment(Qt.AlignmentFlag.AlignCenter); col.addWidget(pic,1); self.photos.append(pic)
        self.reason=QLabel(); self.reason.setWordWrap(True); compare.addWidget(self.reason)
        bar=QHBoxLayout(); layout.addLayout(bar)
        self.choose=QPushButton('Chọn tấm này'); bar.addWidget(self.choose)
        self.choose.clicked.connect(lambda:self._edit(on_representative,self.current_id()))
        self.decision_buttons = []
        for title,call in [('Giữ ảnh',lambda:on_set_decision(self.current_id(),True)),('Bỏ ảnh',lambda:on_set_decision(self.current_id(),False)),
                           ('Hoàn tác',on_undo),('Làm lại',on_redo),('Đóng',self.accept)]:
            button=QPushButton(title); bar.addWidget(button); button.clicked.connect(lambda _,f=call:self._edit(f))
            if title in ("Giữ ảnh", "Bỏ ảnh"):
                self.decision_buttons.append(button)
        self.list.currentRowChanged.connect(self._selected)
        self.partner.currentIndexChanged.connect(self._show)
        self.region.currentIndexChanged.connect(self._show)
        self.person.currentIndexChanged.connect(self._show)
        self.full.clicked.connect(lambda:self._show(high=True))
        self._refresh()
        self.timer=QTimer(self); self.timer.setInterval(600); self.timer.timeout.connect(self._new_members); self.timer.start()

    def _switch_scene(self, index):
        group = self.scene_picker.itemData(index)
        set_id = self.scene_picker.itemData(index, Qt.ItemDataRole.UserRole + 1)
        member = next((r for r in self.current_records() if r.decision.group_id == group and
                       (not set_id or r.quality_evidence[KEY].get("set_id") == set_id)), None)
        if member:
            self.group_id, self.anchor, self.set_id = group, member.asset.asset_id, set_id
            self._refresh()

    def current_id(self):
        item=self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else self.anchor

    def _edit(self, callback, *args):
        callback(*args)
        if self.isVisible():
            self._refresh()

    def _new_members(self):
        if not self.isVisible():
            return
        records=self.current_records()
        anchor=next((r for r in records if r.asset.asset_id==self.anchor),None)
        if not anchor or not anchor.decision.group_id:
            return
        if self.set_id and anchor.quality_evidence[KEY].get("set_id") != self.set_id:
            self.set_id = anchor.quality_evidence[KEY].get("set_id")
        updated=[r for r in records if r.decision.group_id == anchor.decision.group_id
                 and (not self.set_id or r.quality_evidence[KEY].get("set_id") == self.set_id)]
        old=set(self.members)
        if {r.asset.asset_id for r in updated} != old or any(self.members.get(r.asset.asset_id) is not r for r in updated):
            self.group_id=anchor.decision.group_id
            self._refresh()
            added=len(set(self.members)-old)
            if added:
                self.summary.setText(self.summary.text()+f' · +{added} ảnh cùng cảnh')
        elif active := self.members.get(self.current_id()):
            # History verification can mark an existing model object in place.
            self._update_choose(active)
            self._update_peer_caption(self.members.get(self.partner.currentData()))

    def _refresh(self):
        current=self.current_id()
        scroll=self.list.verticalScrollBar().value()
        updated={r.asset.asset_id:r for r in self.current_records() if r.decision.group_id == self.group_id
                 and (not self.set_id or r.quality_evidence[KEY].get("set_id") == self.set_id)}
        from .review_order import review_order
        ordered, _ = review_order(updated.values())
        keys = [r.asset.asset_id for r in ordered]
        self.members={k:updated[k] for k in keys}
        if not self.members:
            return
        from collections import defaultdict
        groups = defaultdict(list)
        for r in self.current_records():
            if r.decision.group_id and r.quality_evidence.get(KEY):
                groups[r.decision.group_id].append(r)
        self.scene_picker.clear()
        for group, members in sorted(groups.items(), key=lambda pair: min(_name(r) for r in pair[1])):
            names = sorted(_name(r) for r in members)
            sets = {r.quality_evidence[KEY].get("set_id") for r in members} - {None}
            self.scene_picker.addItem(f"{names[0]} – {names[-1]} · {len(members)} ảnh · {len(sets)} bộ trùng", group)
            for set_id in sorted(sets):
                subset = [r for r in members if r.quality_evidence[KEY].get("set_id") == set_id]
                rel = subset[0].quality_evidence[KEY]
                label = rel.get("group_name") or set_id
                self.scene_picker.addItem(f"Nhóm {label} · {len(subset)} ảnh", group)
                self.scene_picker.setItemData(self.scene_picker.count() - 1, set_id, Qt.ItemDataRole.UserRole + 1)
        current_group = (self.scene_picker.findData(self.set_id, Qt.ItemDataRole.UserRole + 1)
                         if self.set_id else self.scene_picker.findData(self.group_id))
        self.scene_picker.setCurrentIndex(current_group)
        self.summary.setText("Chọn ảnh ở danh sách bên trái. Ảnh bên phải dùng để đối chiếu.")
        self.list.blockSignals(True); self.list.clear()
        for k,r in self.members.items():
            labels = [relation_label(r)]
            if needs_review(r):
                labels.append("Cần duyệt")
            elif visible_override(r) is not None:
                labels.append(manual_choice_text(r))
            self.list.addItem(_name(r) + '\n' + ' · '.join(filter(None, labels)))
            self.list.item(self.list.count()-1).setData(Qt.ItemDataRole.UserRole,k)
        self.list.setCurrentRow(keys.index(current) if current in updated else 0)
        self.list.verticalScrollBar().setValue(scroll); self.list.blockSignals(False); self._selected()

    def _selected(self, *_):
        r=self.members.get(self.current_id())
        if not r:
            return
        rel=r.quality_evidence[KEY]
        preferred=rel.get('representative_id')
        if not preferred or preferred == r.asset.asset_id:
            preferred=next((k for k,v in self.members.items() if k!=r.asset.asset_id and rel.get('set_id') and v.quality_evidence[KEY].get('set_id')==rel['set_id']),rel.get('peer_id'))
        self.partner.blockSignals(True); self.partner.clear()
        for k,a in self.members.items():
            if k != r.asset.asset_id:
                self.partner.addItem(_name(a),k)
        i=self.partner.findData(preferred)
        self.partner.setCurrentIndex(max(0,i)); self.partner.blockSignals(False)
        self.person.blockSignals(True); self.person.clear()
        for i,p in enumerate(_people(r),1): self.person.addItem(f'Người {i}',p)
        self.person.blockSignals(False)
        self._update_choose(r)
        self._show()

    def _update_choose(self, record):
        relation = record.quality_evidence[KEY]
        has_set = bool(relation.get("set_id"))
        is_rep = relation.get("representative_id") == record.asset.asset_id
        self.choose.setToolTip("Ảnh này đang là đại diện." if is_rep else
                               "Giữ ảnh bên trái làm đại diện của bộ trùng." if has_set else
                               "Hai ảnh mới được gom cùng cảnh. Chưa xác nhận có thể thay thế nhau.")
        multiple = relation.get("exception") == "MULTIPLE_KEPT"
        self.choose.setVisible(has_set and not relation.get("single_clean_pick"))
        self.choose.setEnabled(has_set and (not is_rep or multiple) and has_deliverable_source(record))
        if multiple:
            self.choose.setToolTip("Thay các lựa chọn Giữ trước đó trong bộ này bằng một ảnh đại diện. Có thể hoàn tác.")

    def _update_peer_caption(self, peer):
        caption = f"Ảnh đối chiếu · {_name(peer)} · {comparison_status_text(peer)}" if peer else ""
        self.names[1].setText(caption)
        self.photos[1].setAccessibleName(caption)

    def _show(self,*_,high=False):
        records=[self.members.get(self.current_id()),self.members.get(self.partner.currentData())]
        self._update_peer_caption(records[1])
        if not records[0]: return
        self.names[0].setText("Ảnh đang chọn · " + _name(records[0]))
        from .photo_actions import label_choices
        label_choices(*self.decision_buttons, _name(records[0]), comparing=records[1] is not None)
        rel=records[0].quality_evidence[KEY]
        lines=[relation_label(records[0]),rel.get('reason','')]
        if rel.get('set_id') and rel.get('representative_id') == self.current_id():
            lines.append('Ảnh trùng · '+', '.join(_name(r) for r in self.members.values() if r is not records[0] and r.quality_evidence[KEY].get('set_id') == rel['set_id']))
        peer=self.members.get(rel.get('peer_id'))
        if peer: lines.append('Tấm đối chiếu · '+_name(peer))
        self.reason.setText('\n'.join(filter(None,lines)))
        boxes = [_crop(r, self.person.currentData(), self.region.currentData()) if r else None for r in records]
        key = tuple(
            (r.asset.asset_id, r.asset.path, r.asset.media_type, r.asset.companions,
             r.source_fingerprints, has_deliverable_source(r), r.thumbnail_png, box) if r else None
            for r, box in zip(records, boxes)
        )
        if not high and key == self._preview_key:
            return
        self._preview_key = deepcopy(key)
        self.cancelled.set()
        self.cancelled = Event()
        self.generation += 1
        for i, (r, box) in enumerate(zip(records, boxes)):
            if not box:
                self.photos[i].setText('Chưa định vị được vùng tương ứng.'); continue
            if high:
                self.photos[i].setText('Đang đọc file gốc…')
                QThreadPool.globalInstance().start(_CropJob(r,box,self.results,self.generation,i,self.cancelled)); continue
            pic=QPixmap(); pic.loadFromData(r.thumbnail_png)
            if pic.isNull():
                self.photos[i].setText('Bấm Xem crop từ file gốc.'); continue
            x,y,w,h=box
            tile=pic.copy(round(x*pic.width()),round(y*pic.height()),max(1,round(w*pic.width())),max(1,round(h*pic.height())))
            self._set_image(i,tile)

    def _set_image(self,i,pic):
        self.photos[i].setPixmap(pic.scaled(270,330,Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation))

    def _crop_ready(self,generation,i,png):
        if generation != self.generation or not self.isVisible(): return
        pic=QPixmap()
        if png and pic.loadFromData(png): self._set_image(i,pic)
        else: self.photos[i].setText('Không lấy được crop đã xác minh. Cần duyệt.')
