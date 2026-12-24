# 03 — Kiến trúc source và dữ liệu OTIS_CULLING

**Phạm vi:** OTIS_CULLING, bản phát hành đầu tiên (số hiệu nội bộ `1.0.0`, không hiển thị). Đây là đặc tả tái tạo hành vi hiện có, đọc từ mã nguồn và kiểm tra đối chiếu với các test. Những mục ghi “contract độc lập”, “legacy” hoặc “experimental” không được hiểu là chức năng đã mở trong giao diện bản hiện tại.

Tài liệu đi cùng: [01 — Sản phẩm](01_SAN_PHAM_VA_CHUC_NANG.md), [02 — Giao diện](02_GIAO_DIEN_VA_TUONG_TAC.md), [04 — Models và thuật toán](04_MODELS_VA_THUAT_TOAN.md), [05 — Build, kiểm thử và tái tạo](05_BUILD_KIEM_THU_VA_TAI_TAO.md). Các liên kết `../src/`, `../tests/`, `../tools/` trỏ vào mã nguồn trong cùng repository; file chạy [OTIS_CULLING.exe](../OTIS_CULLING.exe) nằm ở thư mục gốc, cạnh thư mục [models](../models/). Tên test được dùng làm oracle hành vi, **không phải tuyên bố chúng vừa được chạy trong quá trình soạn tài liệu này**; kết quả thực thi và điều kiện môi trường thuộc tài liệu 05.

## 1. Những quyết định kiến trúc phải giữ đúng

Bản hiện tại là ứng dụng desktop Python/PySide6. Điểm vào [launch.py](../launch.py) gọi `multiprocessing.freeze_support()`, sau đó `otis_culling.app.main()`. Hàm `main()` tạo hoặc dùng lại `QApplication`, cài icon, chọn style Fusion, tạo `MainWindow(workflow_version=3)` và chạy Qt event loop. Constructor `MainWindow` vẫn mặc định version 2 để giữ tương thích API/test; không được suy ra bản EXE chạy workflow 2 từ mặc định constructor. [app.py](../src/otis_culling/app.py)

Có **hai họ contract và hai mô hình persistence song song**:

| Họ | Thành phần | Vị trí trong bản chạy |
|---|---|---|
| Desktop đang hoạt động | `core.CullingSettings`, `core.PhotoAsset`, `core.PhotoDecision`, `engine.PhotoAnalysis`, `SessionStore`, `SessionCatalog`, `ReviewHistory` | MainWindow, worker phân tích, model Qt, lịch sử, transfer sử dụng trực tiếp |
| Domain CM02–CM06 | DTO frozen trong `domain/contracts.py`, settings đã validate, `ProjectRepository`, `DecisionService`, `RunController`, `SettingsController` | Contract độc lập có tests; MainWindow không điều phối phiên qua `RunController` và không dùng `ProjectRepository` làm catalog |
| Cầu nối có hoạt động | `SourceScanner` trả DTO domain; `to_legacy_assets()` chuyển sang asset desktop; serializer settings dùng validator domain | Phải giữ danh tính, companion, orientation, timestamp và trạng thái khi đi qua adapter |
| Nhánh cũ còn được giữ | `analysis.scan_folder()`, `analyze_folder()`, `PreviewWorker` và APIs workflow 2 | Được tests/API gọi; workflow 3 bình thường dùng streaming |
| Nhánh bị khóa | `MoveService` experimental, public `commit_physical_move()` | Không có thao tác MOVE tiến tới mới từ UI hiện tại; recovery của giao dịch đã lưu vẫn có UI |

Nguồn: [core](../src/otis_culling/core.py), [contracts](../src/otis_culling/domain/contracts.py), [repository](../src/otis_culling/storage/repository.py), [adapter](../src/otis_culling/sources/compat.py), [run controller](../src/otis_culling/workflows/run_controller.py).

Hồ sơ kiến trúc cũ (không còn trong repository) từng đề xuất một cây `core/`, `workers/`, `ui/`, một `TransferService.commit(plan,cancel)`, cùng `projects.db` đầy đủ. Mã nguồn hiện tại thực tế dùng cây và API được ghi ở đây.

### 1.1. Bản đồ module theo trách nhiệm

| Lớp | Files/symbol chính | Trách nhiệm và ranh giới |
|---|---|---|
| Khởi động, điều phối Qt | `launch.py`, `app.py:main, MainWindow, AnalysisWorker, PreviewWorker, HistoryPreviewWorker` | Sở hữu vòng đời, generation, kết quả đang xem, connection GUI, điều kiện mở transfer |
| Data và quyết định hiển thị | `core.py`, `engine.py:PhotoAnalysis` | Asset logic, override, evidence; outcome là ba giá trị, không chỉ boolean |
| Nguồn vật lý | `sources/scanner.py, pairing.py, compat.py, exif.py, fingerprints.py, raw_decoder.py` | Quét chỉ đọc, ghép JPG/RAW/XMP, phát hiện xung đột, attestation bằng SHA-256 |
| Điều phối scoring | `workflows/stream_analysis.py`, `engine.py:analyze_asset, finalize_groups` | Pipeline streaming, checkpoint, callback snapshot, final manifest |
| Chất lượng và models | `analysis.py`, `media/quality_metrics.py`, `models/*`, `face.py` | Decode upright RGB, số đo, IPC model, provider/manifest. Chi tiết thuật toán ở tài liệu 04 |
| Culling và review nâng cao | `culling/groups.py, scenes.py, moments.py, variants.py, decision_policy.py, merge_review.py` | Nhóm/cảnh/moment, policy, đại diện, nguồn ghép |
| Presentation Qt | `photo_grid.py`, `desktop/photo_model.py`, `desktop/*`, `ui.py` | View/model/delegate, selection, detail, filters; chọn nhiều ảnh độc lập với quyết định |
| Persistence phiên | `storage/session_catalog.py, review_locks.py, workflow_catalog.py, transactions.py`, `desktop/review_controller.py` | Snapshot, ledger, migrations, undo/redo, bảo vệ lựa chọn giữa các lần scan |
| Cache | `storage/analysis_checkpoints.py`, `media/thumbnail_cache.py`, `culling/moment_cache.py, pixel_identity.py` | Cache có những identity khác nhau; không được gộp thành một cache key chung |
| Học gu | `learning/preferences.py, studio.py, studio_model.py, pitch.py` | Thống kê legacy, gợi ý v3, calibration pitch; consent và revision là điều kiện đầu vào |
| File transaction | `transfers/plan.py, preflight.py, copy_transaction.py, multi_root_copy.py, copy_manifest.py, journal.py, windows_locks.py, move_transaction.py` | Immutable plan, no-overwrite publication, journal, resume và restore có kiểm tra |
| Chẩn đoán và release | `diagnostics/reports.py, run_trace.py, release_gate.py`, `tools/*` | Xuất bằng chứng/chẩn đoán, test/build gate; không thay thế outcome của runtime |

### 1.2. Sơ đồ dữ liệu và quyền sở hữu

```mermaid
flowchart TB
    UI["MainWindow và model Qt"] --> AW["AnalysisWorker"]
    AW --> SC["Enumerator và SourceScanner"]
    SC --> AD["Adapter PhotoAsset"]
    AD --> EN["analyze_asset và grouping"]
    EN --> MP["Tiến trình model riêng"]
    EN --> CK["Checkpoint SQLite của worker"]
    EN --> EV["Snapshot qua queued signals"]
    EV --> UI
    UI --> DB["SessionCatalog và review ledger"]
    DB --> TP["Transfer preview có revision"]
    TP --> TX["COPY worker và journal"]
```

Connection của catalog thuộc GUI và dùng chung cho settings, review, learning ledger. Worker phân tích mở **connection checkpoint riêng trong thread của nó**. Worker model không sửa catalog; worker transfer dùng journal/index của giao dịch, không tái diễn giải quyết định ảnh. Những transaction này không cùng một database transaction, vì vậy UI chỉ hiển thị hoàn tất sau đúng điểm commit của từng tầng.

## 2. Contract dữ liệu chính xác

### 2.1. Họ desktop: dữ liệu thật đi qua engine và UI

Ba dataclass trong [core.py](../src/otis_culling/core.py) đều mutable.

| DTO | Fields và mặc định |
|---|---|
| `PhotoAsset` | Bắt buộc `asset_id:str, path:Path, root:Path, relative_path:str`; `width:int=0, height:int=0, captured_at:float=0.0, is_readable:bool=True, media_type:str="JPG", companions:tuple[Path,...]=(), source_dimensions_known:bool=False, timestamp_confidence:str="PROVIDED", pair_conflict:bool=False` |
| `PhotoDecision` | Bắt buộc `asset_id:str`; `issues:set[str]=set(), auto_keep:bool=True, override:bool\|None=None, reason_codes:list[str]=[], machine_rank:int\|None=None, group_id:str\|None=None, revision:int=0`. Mutable containers dùng `default_factory`, không dùng chung giữa instances |
| `PhotoAnalysis` | Bắt buộc `asset:PhotoAsset, decision:PhotoDecision`; `thumbnail_png:bytes=b"", sharpness:float\|None=None, phash:bytes\|None=None, color_signature:tuple[float,...]\|None=None, status:str="OK", eye_status:str="UNAVAILABLE", face_count:int=0, face_regions:list[tuple[float,float,float,float]]=[], diagnostics:list[str]=[], source_fingerprints:dict[str,dict]={}, face_evidence:dict={}, quality_evidence:dict={}, workflow_version:int\|None=None` |

`PhotoAnalysis` được định nghĩa tại [engine.py](../src/otis_culling/engine.py). `phash` hiện hành là đúng 32 bytes; mã hex persisted dài 64 ký tự. `source_fingerprints` dùng **đường dẫn vật lý dạng chuỗi làm key**, gồm primary và mọi companion; value gồm `size_bytes, mtime_ns, sha256`.

`PhotoDecision.is_kept` chỉ chọn `auto_keep` hay `override`. Nó không đủ để dùng làm quyết định xuất file. Các API phải phân biệt:

- `set_manual(value:bool)`: ép boolean, gán override, tăng revision một đơn vị.
- `record_outcome(record) -> bool | None`: trả True cho KEEP, False cho REJECT, None cho chưa có quyết định giao ảnh.
- `disposition(record)`: có thể là `keep, reject, review, technical, source`, tùy policy/evidence.
- `needs_review(record)`: kiểm tra disposition `review`, không đồng nhất với mọi outcome None.
- `matches_review_issue(category)`: BLUR bao gồm BLUR và BLUR_SUSPECTED_GLOBAL; EYES_CLOSED bao gồm EYES_CLOSED, HEAD_DOWN_EYE, EYE_UNCERTAIN; ANY khớp mọi ảnh.
- `visible_override(record)` có logic riêng với ảnh dự phòng trong bộ `single_clean_pick`. Không lấy riêng `override=True` để đảm bảo được xuất; dùng outcome chính thức.

Ví dụ nguồn hỏng, cặp nguồn xung đột, evidence cũ, hoặc ảnh dự phòng trong cùng một moment có thể không cho kết quả giống `decision.is_kept`. Tài liệu 04 mô tả thứ tự policy đầy đủ. Test liên quan: [test_v3_review_disposition.py](../tests/integration/test_v3_review_disposition.py), [test_effective_review_summary.py](../tests/ui/test_effective_review_summary.py).

### 2.2. Họ domain frozen và enums

Các enum là `StrEnum`, giá trị serialized trùng chuỗi dưới đây. [contracts.py](../src/otis_culling/domain/contracts.py)

| Enum | Giá trị |
|---|---|
| `SourceMode` | JPG_PLUS_RAW, RAW_ONLY |
| `TransferMode` | COPY, MOVE |
| `CollisionPolicy` | SKIP, RENAME_NEW |
| `DecisionValue` | KEEP, REJECT, PENDING |
| `DecisionOrigin` | AUTO, USER, UNDECIDED |
| `RunState` | CREATED, SOURCE_PREVIEW_READY, SCANNING, ANALYZING, GROUPING, READY_FOR_REVIEW, PAUSED, CANCELLED, FAILED, COMPLETED |
| `PhotoReadStatus` | OK, UNREADABLE, UNSUPPORTED, MISSING_SOURCE, PAIR_CONFLICT |
| `RunPhase` trong workflows/events | SCANNING, ANALYZING, GROUPING |

| DTO domain frozen | Fields và defaults quan trọng |
|---|---|
| `SourceRoot` | `root_id:str, path:Path, kind:str` với kind JPG/RAW; `scan_recursively:bool=True` |
| `SourceRoots` | `jpg_root:SourceRoot\|None=None, raw_root:SourceRoot\|None=None, mode:SourceMode=JPG_PLUS_RAW` |
| `SourceFingerprint` | `size_bytes:int, mtime_ns:int, quick_sha256:str\|None=None, full_sha256:str\|None=None` |
| `PhotoAsset` | `asset_id, root_id, source_path:Path, relative_path, media_type, fingerprint` bắt buộc; width/height/orientation/captured_at_utc tùy chọn mặc định None; `timestamp_confidence="UNKNOWN", family_id=None, read_status=OK` |
| `AssetFamily` | `family_id:str, primary_asset_id:str, member_paths:tuple[Path,...], status:str="SINGLE", reason:str\|None=None` |
| `PairingReport` | `families:tuple[AssetFamily,...]`; conflicts, orphan_jpg_ids, orphan_raw_ids đều tuple rỗng mặc định |
| `ScanReport` | `assets:tuple[PhotoAsset,...], pairing:PairingReport, diagnostics:tuple[str,...]=()` |
| `CullingRun` | `run_id, project_id:str; generation:int; state:RunState; roots:SourceRoots; settings_json:str; revision:int; created_at_utc,updated_at_utc:datetime`; không có defaults |
| `DecisionRecord` | run_id, asset_id bắt buộc; `auto_decision=PENDING, manual_override=None, issues=frozenset(), reason_codes=(), origin=UNDECIDED, revision=0, updated_at_utc=utc_now()`; `effective_decision=manual_override or auto_decision` |
| `DecisionSnapshot` | `run_id:str, revision:int, decisions:tuple[DecisionRecord,...], keep_count,reject_count,pending_count:int, issue_counts:Mapping[str,int]` |
| `MigrationReport` | `imported:int, skipped:int, errors:tuple[str,...]=()` |
| `Diagnostic` | `code:str, message_vi:str, severity:str="WARN", asset_id:str\|None=None, retryable:bool=False` |
| `RGBImage` | `asset_id:str, width:int, height:int, rgb24_bytes:bytes, orientation_applied:bool=True` |
| `RootInspection` | `root:SourceRoot, supported_files:int, unsupported_files:int, warnings:tuple[str,...]=()` |
| `AppEvent` | `run_id:str, generation:int, revision:int, phase:RunPhase, completed:int, total:int, payload:dict[str,Any]={}` |

Đừng thay `AppEvent` thật bằng event envelope trong hồ sơ thiết kế cũ: source hiện tại không có các fields `event_id, kind, occurred_at_utc` ở DTO này. Đừng nhầm `domain.DecisionSnapshot` với tuple alias cùng tên ở `transfers/plan.py`.

## 3. Cài đặt: defaults, validation và thời điểm đóng băng

### 3.1. 21 fields của settings desktop

[core.CullingSettings](../src/otis_culling/core.py) có 21 fields sau. Đây là **defaults của dataclass**, chưa phải toàn bộ settings được profile gán khi bắt đầu run.

| Field | Type | Default |
|---|---|---|
| blur_sensitivity | int | 67 |
| eye_sensitivity | int | 67 |
| duplicate_sensitivity | int | 50 |
| keep_policy | str | PERCENT |
| keep_percent | int | 30 |
| keep_count | int | 3 |
| source_mode | str | JPG_PLUS_RAW |
| recursive_scan | bool | True |
| transfer_mode | str | MOVE |
| destination_root | Path hoặc None | None |
| output_keep_template | str | `{tên gốc} da loc` |
| output_reject_template | str | `{tên gốc} loi` |
| intentional_tilt_deg | float | 10.0 |
| tilt_enabled | bool | False |
| dark_warning_enabled | bool | False |
| learn_preferences | bool | True |
| transfer_target | str | KEEP |
| workflow_version | int | 2 |
| minimum_eye_openness | float | 0.13 |
| studio_pitch_deg | float hoặc None | None |
| decision_policy | dict hoặc None | None |

Settings domain frozen gồm các fields trên, chuyển source/transfer/collision sang enum, thêm 8 fields: `schema_version:int=2`, `down_pose_deg:float=12.0`, `source_file_type_preference:str="raw"`, `collision_policy=RENAME_NEW`, `use_gpu:bool=False`, `worker_count:int=0`, `show_face_boxes:bool=True`, `allow_pair_keep_both:bool=False`. [domain/settings.py](../src/otis_culling/domain/settings.py)

Các fields domain không có counterpart trong core không tự động có consumer runtime. Ví dụ `use_gpu` và `worker_count` chỉ xuất hiện trong schema/validator, không điều khiển engine hiện tại; `collision_policy=RENAME_NEW` cũng không làm COPY tự đổi tên. `down_pose_deg=12` không phải kết luận rằng mọi bộ đo head-down dùng ngưỡng 12 độ. Ranh giới model/threshold cụ thể xem tài liệu 04.

### 3.2. Validation và serialization

`validate_settings(raw:Mapping[str,Any]) -> domain.CullingSettings` từ chối payload không Mapping, từ chối mọi key lạ (`UNKNOWN_SETTINGS`), ghép default rồi kiểm tra:

- schema_version đúng 2; workflow_version 2 hoặc 3.
- Ba sensitivity là số nguyên 0–100, bool không hợp lệ; keep_count 1–10; keep_percent 10–100 bước 10; worker_count 0–128.
- keep_policy COUNT/PERCENT; source_mode và transfer_mode phải đổi được sang enum; transfer_target KEEP/REJECT; source_file_type_preference raw/jpg.
- minimum_eye_openness nhận int/float thật, 0.04–0.35, đổi thành float. studio_pitch_deg None hoặc số 5–40.
- intentional_tilt_deg 0–90; down_pose_deg 8–20; không nhận bool làm số.
- Các switch boolean phải có type bool.
- destination_root None hoặc str/Path tuyệt đối; tên thư mục đầu ra phải chứa `{tên gốc}`, không có slash, ký tự Windows cấm hoặc `..`.
- decision_policy khi có phải chứa mode hợp lệ, id/name không rỗng, version int >=1, rules/params là dict. Rules dùng mã trong RULES hoặc CONFIRMED_DUPLICATE, enabled bool, action thuộc ACTIONS, fallback keep/review/technical. moment_style off/strict/balanced/compact; dark_fraction 0–1, dark_pixel_level int 0–255, cluster_min int 2–12, cluster_gap 0.5–10.

`serialize_settings()` trả dict, enum thành value, Path destination thành str. `SessionStore.save_settings()` tạo payload đủ schema domain từ defaults rồi đè 21 fields core; `load_settings()` ưu tiên SQLite, fallback JSON khi chưa có row, lỗi đọc/validate trả core defaults. Settings JSON đã đọc không đồng nghĩa migration được phép ghi lại file cũ.

Trong luồng v3, `MainWindow.start_analysis()` gán đúng source_mode đang chọn, ép workflow_version theo launch, rồi gọi `profiles.configure_run()`. Nếu personal switch chưa bật, hàm này dùng factory snapshot mode automatic, tên “Lọc tiêu chuẩn”, đặt `learn_preferences=False, studio_pitch_deg=None`. Sau đó mới gọi `studio.for_new_analysis()`. `AnalysisWorker` deepcopy settings để UI không sửa ngược cấu hình đang chạy. Retry giữ settings của worker thất bại khi roots còn khớp; không ngầm áp dụng profile mới vào checkpoint cũ. [profile_editor.py](../src/otis_culling/desktop/profile_editor.py), [app.py](../src/otis_culling/app.py)

`keep_quota(n,settings)` của core: n<=0 trả 0; COUNT clamp từ 1 tới n; PERCENT dùng ceiling `(n*percent+99)//100`, ít nhất 1 khi n>0. Ví dụ 7 ảnh ở 30% cho quota 3. Đây là helper/luồng quota legacy; quy tắc giữ một đại diện v3 còn bị chi phối bởi scene/moment policy ở tài liệu 04.

## 4. Nguồn, danh tính, metadata và ghép family

### 4.1. Ba namespace asset ID không được tráo đổi

| Đường đi | Công thức identity |
|---|---|
| `workflows.source_roots()` | root được resolve strict; `root_id = sha1(kind + "|" + str(path).casefold())[:20]` |
| Domain `compute_asset_id(root_id,relative,role)` | Chuẩn hóa separator thành slash; SHA-256 của `root_id.casefold() + "|" + relative.casefold() + "|" + role.upper()` |
| Scanner v3 `exact_case_ids=True` | SHA-256 của `root_id + "|" + relative + "|" + role`, giữ exact case đường dẫn tương đối |
| Legacy `analysis.scan_folder()` | SHA-1 của `str(root).casefold() + "|" + relative.casefold()` |
| Family scanner | SHA-256 của `"family|" + primary_asset_id` |

`compute_asset_id()` từ chối relative rỗng, absolute/drive, dấu hai chấm, thành phần rỗng, dot hoặc dot-dot; root_id/role phải không rỗng. Đổi root path có thể đổi asset ID khi scan mới. Relink lịch sử giữ asset ID đã lưu; không phát minh lại ID từ vị trí mới. [ids.py](../src/otis_culling/domain/ids.py), [scanner.py](../src/otis_culling/sources/scanner.py), [stream_analysis.py](../src/otis_culling/workflows/stream_analysis.py), [analysis.py](../src/otis_culling/analysis.py)

### 4.2. SourceScanner

`ScanOptions(recursive=True, follow_reparse_points=False, extensions=tuple(sorted(SUPPORTED)), exact_case_ids=False)`. Thực thi luôn bỏ qua reparse points; trường follow_reparse_points không bật việc đi theo junction/symlink trong code hiện hành.

Supported: JPG/JPEG; RAW CR2/CR3/NEF/ARW/DNG/RAF; PNG/WEBP/BMP/TIF/TIFF; XMP. XMP là physical companion, không tự thành ảnh để review. `scan(roots,options,cancel=None,*,on_batch=None,batch_size=8)` từ chối batch_size<1, không có root, root_id trùng, kind ngoài JPG/RAW, root không phải thư mục hoặc root junction/symlink. Hai role trỏ đúng cùng canonical base chỉ được enumerate một lần.

Quét dùng `os.scandir`, không đi theo link. Mọi entry được kiểm tra reparse, file thường, extension, canonical path nằm dưới root. Cancel được kiểm tra cả giữa folder và entry. Lỗi directory/entry được giữ thành diagnostics `SOURCE_SCAN_IO`, `SOURCE_ENTRY_IO`; v3 exact_case_ids thử lại directory một lần, ghi `SOURCE_SCAN_RETRY`. Header ảnh hỏng không làm mất row: read_status UNREADABLE, diagnostic IMAGE_UNREADABLE.

First batch phát ngay physical file đầu tiên; các batch sau theo batch_size mặc định 8. Scanner giữ physical records để cuối cùng gọi `pair_physical()`. Nếu không dùng exact IDs, các path khác case được sort ổn định, record đầu giữ folded ID, record sau dùng SHA-256 namespace `case-conflict`. Phát hiện CASEFOLD_COLLISION không được coi như bằng chứng có quyền gộp hoặc ghi đè file.

### 4.3. Pairing chính xác

`RawPairer.pair(physical_assets, mode=JPG_PLUS_RAW)` bucket theo **relative parent casefold + stem casefold**, cho phép hai root JPG/RAW tương ứng ghép nhau, không ghép `A/DSC1` với `B/DSC1`.

- Hơn một JPG hoặc hơn một RAW trong bucket: PAIR_DUPLICATE_STEM. Tạo family riêng cho từng primary được phép bởi mode, status PAIR_CONFLICT, không tự gán companion mơ hồ.
- Cặp JPG/RAW khác root, cùng confidence EXIF hoặc cùng FALLBACK_MTIME, chênh hơn 300 giây: PAIR_TIME_CONFLICT. Mỗi primary giữ XMP thuộc root của nó, không tự ghép hai ảnh.
- JPG_PLUS_RAW: ưu tiên JPG làm primary, RAW+XMP là companions; không có JPG thì RAW vẫn được giữ thành logical asset và ghi orphan_raw_id. OTHER thành family riêng.
- RAW_ONLY: có RAW thì RAW làm primary và nhận members của bucket; không có RAW thì chỉ ghi orphan JPG, không xuất JPG thành card.
- XMP không có JPG/RAW: ORPHAN_XMP; không sinh card.
- Các family sort theo primary_asset_id; member paths deduplicate theo exact str rồi sort ổn định.

`to_legacy_assets(report,roots)` truyền nguyên asset ID, source root/path, companions, pair_conflict, readability và timestamp. Nó áp dụng đổi width/height cho EXIF orientation 5/6/7/8, trong khi raw pixels của scanner chưa được decode. [pairing.py](../src/otis_culling/sources/pairing.py), [compat.py](../src/otis_culling/sources/compat.py)

### 4.4. Thời gian, orientation và RAW

`inspect_jpeg()` ưu tiên DateTimeOriginal cùng OffsetTimeOriginal trong ExifIFD, hỗ trợ writers đặt ở IFD0; fallback DateTime cùng OffsetTime. Chỉ khi có timezone parse hợp lệ mới gọi confidence EXIF và chuyển UTC. Thiếu offset không được giả vờ là UTC: dùng mtime, confidence FALLBACK_MTIME.

`load_rgb(path,max_side=1600)` trả RGB uint8 contiguous đã upright. Ảnh thường dùng ImageOps.exif_transpose **trước** resize Lanczos. RAW dùng rawpy: ưu tiên embedded JPEG (có exif_transpose), rồi BITMAP, rồi postprocess camera white balance, no_auto_bright, 8-bit sRGB. Không có decoder hoặc preview hỏng trả UnsupportedRawPreview; record vẫn hiện UNSUPPORTED/RAW_UNSUPPORTED. RAW dimensions trong analysis thường là dimensions frame đã decode; source_dimensions_known=False, không khẳng định là độ phân giải sensor nguyên gốc.

`RawDecoder.decode_preview(path,max_side=512)` là API DTO khác: hỗ trợ sáu extension; size<8 trả diagnostic; trả RGBImage hoặc Diagnostic. Không thay response thất bại bằng dữ liệu giả. [exif.py](../src/otis_culling/sources/exif.py), [raw_decoder.py](../src/otis_culling/sources/raw_decoder.py), [engine.py](../src/otis_culling/engine.py)

### 4.5. Fingerprint là ràng buộc với nội dung đã phân tích

`capture_source_fingerprints(paths,should_cancel=None)` đọc block 1 MiB, SHA-256 đầy đủ. Trước đọc, khi mở handle, sau đọc và sau khi đóng, so sánh `(dev,ino,size,mtime_ns)`; mọi parent được lstat để chặn symlink/reparse, bản thân file phải regular. Cancel phát `FingerprintCancelled`; file bị thay đổi phát SOURCE_CHANGED_DURING_ANALYSIS. Kết quả không có file_id nhưng có size,mtime_ns,sha256. Transfer plan sẽ bổ sung file_id ở thời điểm preflight.

Trong v3, sau inference primary còn được hash lại để không gắn số đo cũ vào nội dung đã bị thay trong lúc model chạy. Companion cũng phải có fingerprint trước khi làm session/transfer. Các test quan trọng: [source_roots_and_exif](../tests/integration/test_source_roots_and_exif.py), [camera_metadata_scan](../tests/integration/test_camera_metadata_scan.py), [analysis_source_fingerprints](../tests/integration/test_analysis_source_fingerprints.py), [v3_stream_analysis](../tests/integration/test_v3_stream_analysis.py).

## 5. Pipeline phân tích, events và vòng đời

### 5.1. Luồng v3 hoạt động

`analyze_stream(roots,settings,*,face_analyzer=None,checkpoint_store=None,resume_cached=False,should_cancel=lambda:False,on_found=None,on_photo=None,on_progress=None,on_live_groups=None,on_manifest=None,scanner=None)` là entry streaming. Nó tạo ScanOptions recursive theo settings, exact_case_ids=True. Nếu có checkpoint nhưng không resume_cached, xóa rows của analysis context hiện tại trước khi chạy. [stream_analysis.py](../src/otis_culling/workflows/stream_analysis.py)

1. `scan_events()` mở một Python Thread tên “OTIS source enumeration”, dùng `Queue(maxsize=2)`. Put/get poll 0.05 giây. Producer phát `("batch",physical_assets)`, rồi `("complete",ScanReport)`; exception thành `("error",exception)`.
2. Consumer bucket physical members theo relative parent/stem. Mỗi bucket bị chạm được pair lại; on_found báo tổng logical assets hiện biết. Đây là số tìm được đang thay đổi, không phải mẫu số hoàn tất cuối cùng.
3. `score()` gọi `engine.analyze_asset()`, có prior của cùng asset trong run. RAW đến trước JPG trong JPG_PLUS_RAW được chấm nhưng chưa publish card ổn định; khi JPG xuất hiện, RAW evidence trung gian không còn là primary được loại khỏi map results.
4. Mỗi row thay đổi được ghi checkpoint. `on_photo(deepcopy(row),published_count,0)` phát snapshot; tổng bằng 0 trong giai đoạn chưa chốt manifest. Không đưa object sẽ tiếp tục bị ranking sửa trực tiếp sang Qt thread.
5. Khi đã có ít nhất 2 ảnh, phát nhóm tạm ở mỗi ảnh đến số 16, sau đó mỗi bội 16; cửa sổ gần nhất tối đa 128 assets. Đây là preview bounded, chưa phải grouping toàn phiên.
6. Khi scan complete, gọi on_manifest với canonical assets và diagnostics. Final pass rehash mọi family. Primary đổi phải đo lại; companion thêm muộn chỉ làm mới member fingerprints nếu primary còn hợp lệ. Chỉ ghi checkpoint lại khi row thực sự khác prior.
7. Lấy results theo canonical manifest rồi `finalize_groups()`. Toàn phiên mới được dùng cho grouping cuối. FingerprintCancelled khiến streaming trả list rỗng; các snapshot đã publish và checkpoint riêng vẫn có thể tồn tại, nhưng không được báo phiên hoàn tất.
8. Generator luôn đóng, stop event được set và enumerator được join trong finally. Không được bỏ lại enumerator chạy nền khi cancel hoặc exception.

Khi pool lane đang hoạt động (selector 4, Auto performance bật), coordinator dùng lịch liên tục (PR-01): batch discovery được admit vào pool ngay khi đến, giới hạn 24 asset submitted-chưa-commit, commit vẫn theo thứ tự discovery và manifest cuối vẫn canonical. RAW primary đến trước JPG trong JPG+RAW không bị đo provisional: nó chờ family closure, JPG đến sau thay thế miễn phí, RAW-only thật được submit sau khi manifest chốt. Companion-only của primary đã chấm được final pass xác minh hash thay vì chấm lại provisional. Lane admission giữ cap 16/cores−2/RAM typical-spike; full-res decode bị giới hạn token đồng thời bằng đúng hệ số spike của planner và hash đọc file trong lane có ngân sách I/O riêng (PR-02). Cache probe bỏ qua hash khi observation store chắc chắn rỗng; trạng thái không chắc chắn vẫn probe như cũ (PR-03). `grayscale_900` tính một lần cho mỗi asset và dùng chung cho pHash/sharpness; lease full-frame đã thử mà thất bại không kích hoạt decode full-res lần hai ngoài lease (PR-04). Chi tiết và bằng chứng: `docs/performance/IMPLEMENTATION_LOG.md`.

Một lần analyze_asset mới: hash family → decode RGB → xác định source dimensions → pHash/sharpness/color signature/thumbnail → quality metrics → face boundary → v3 variant measurements → rehash primary → policy. Face exception chuyển thành diagnostics; lỗi đọc chuyển UNREADABLE, lỗi RAW chuyên biệt thành UNSUPPORTED. V3 bỏ evidence đang xây khi exception đọc xảy ra để tránh trộn số đo dở dang. `finalize_groups()` gọi DuplicateService và có thể tạo CandidateVerifier khi duplicate_sensitivity>0. Nội dung nhóm/model xem tài liệu 04.

`analyze_folder()` vẫn là API batch; assets_override được dùng nguyên list, v3 không override thì scan qua SourceScanner, legacy v2 thì dùng scan_folder. Khác streaming, cancel ở batch trả kết quả đã làm đến lúc đó; GUI vẫn chặn terminal completion nhờ token/generation.

### 5.2. Pause, resume, cancel thực tế

[CancelToken](../src/otis_culling/workflows/cancel.py) có hai threading.Event: stop và resume; resume ban đầu set. `pause()` clear resume nếu chưa cancel; `resume()` set; `cancel()` set cả stop lẫn resume để worker đang pause thoát được. `wait_if_paused(poll_seconds=0.025)` đợi cooperative và trả False khi stop.

`AnalysisWorker.should_cancel()` kiểm Qt interruption hoặc kết quả wait_if_paused. Pause không kill native process và không hủy quyết định người dùng. Resume khi thread vẫn chạy chỉ mở gate. Nếu thread đã dừng và UI có resume_available, Resume đi qua retry_analysis: tạo worker mới, `resume_cached=True, cpu_fallback=True, retry_current=True` trong workflow 3.

Cancel ở MainWindow:

- Đánh dấu có thể retry, dừng source-refresh timer.
- `_discard_analysis_events()` tăng `_live_generation`, dừng render timer, xóa pending progress, cancel live preview/card, cancel token và requestInterruption worker.
- Đặt analysis_finished=False; không bật transfer; chỉ bật tiếp tục khi worker đã idle và roots còn đúng.
- Không biến ảnh chưa xử lý thành REJECT, không tạo session hoàn tất từ phần đã làm.

Sơ đồ dưới đây là **trạng thái logic của desktop**, không phải cột `runs.state` của ProjectRepository:

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Streaming: Bắt đầu generation mới
    Streaming --> Paused: Pause token
    Paused --> Streaming: Resume cùng worker
    Streaming --> Grouping: Manifest đã chốt
    Grouping --> Cleanup: Phân tích xong
    Cleanup --> Saving: Native thread đã thoát
    Saving --> Ready: Catalog commit thành công
    Saving --> Failed: Không lưu được phiên
    Streaming --> Stopping: Cancel và đổi generation
    Paused --> Stopping: Cancel mở pause gate
    Grouping --> Stopping: Cancel
    Stopping --> Retryable: Worker đã dừng
    Failed --> Retryable: Người dùng thử lại
    Retryable --> Streaming: Worker mới và checkpoint
    Ready --> Idle: Về nguồn hoặc phiên khác
```

### 5.3. Chống callback cũ và completion sớm

Mỗi worker có `run_generation`; UI có `_live_generation`, live run ID `ui-run-N` chỉ là ID view, không phải UUID catalog sau lưu. `_accept_analysis_event()` từ chối khi đang đóng, sender QThread không phải worker hiện tại, token đã cancel, generation sai hoặc interruption còn set. Chỉ kiểm `isRunning()` là chưa đủ: native thread có thể đã thoát nhưng signals vẫn đang xếp trong Qt queue.

AnalysisWorker signals: `found(int), manifest(object,object), progress(int,int), photo(object), groups(object), completed(object), failed(str)`. Streaming dùng Semaphore(4) để giới hạn số payload photo/groups chờ GUI tiêu thụ; queued slot release sau khi signal đến GUI. `run()` chỉ đặt _completed_results hoặc _failure_message. Trong finally nó đóng face analyzer, checkpoint, variant worker. `finished` mới gọi queued `_publish_outcome()`; method này xóa payload giữ bởi worker và phát terminal outcome tối đa một lần. Lỗi đóng model xóa kết quả hoàn tất và chuyển MODEL_CLOSE_FAILED. [app.py](../src/otis_culling/app.py)

`MainWindow._analysis_done()` khôi phục verified manual locks, resolve đại diện/nguồn ghép, rồi ghi session. **Chỉ sau record_run thành công** mới set active catalog run ID, replace final model, percent=100, analysis_finished=True và cho phép xét gate transfer. Save thất bại giữ run ID None, disable transfer, progress tối đa 99, báo SESSION_SAVE_FAILED. V3 không có results được coi là chưa hoàn tất và có thể retry, không tạo một phiên thành công 0 ảnh.

LiveProgressController dùng SCANNING=0, bắt đầu ANALYZING=15, tiến độ `15+int(75*completed/total)`, GROUPING=95, complete=100. Tốc độ/ETA đo từ monotonic. Trong streaming UI còn có số “Đã tìm/Đã phân tích”, vì chưa biết total thì không được dùng found count tạm để tạo 100%. [progress_page.py](../src/otis_culling/desktop/progress_page.py)

Tests cần giữ: `test_cancel_after_native_finish_discards_queued_completion`, `test_finished_worker_does_not_retain_hidden_photo_payloads` trong [terminal_analysis_queue](../tests/ui/test_terminal_analysis_queue.py); [analysis_completion_lifecycle](../tests/ui/test_analysis_completion_lifecycle.py); `test_failed_session_commit_cannot_publish_completion_or_enable_transfer` trong [session_lifecycle_atomicity](../tests/ui/test_session_lifecycle_atomicity.py); [stream_checkpoint_writes](../tests/integration/test_stream_checkpoint_writes.py).

### 5.4. RunController domain là contract khác

`RunController(repository)` có start/state/progress/token/subscribe/ingest/pause/resume/cancel/complete. Nó tạo run qua repository, dùng chung project ID trong lifetime controller, generation bắt đầu 1 rồi tăng; state runtime khởi đầu SCANNING. `ingest(run_id,event)` đòi đúng run ID, generation và **revision hiện thời trong DB**; không nhận events khi PAUSED/CANCELLED/FAILED/COMPLETED/READY_FOR_REVIEW, không nhận progress âm hoặc completed>total.

GROUPING event phải completed==total và state trước đó ANALYZING/GROUPING; sau GROUPING không nhận phase khác. Progress không giảm khi total không đổi. `complete()` chỉ từ GROUPING với completed==total mới chuyển READY_FOR_REVIEW. Pause nhớ phase trước, resume khôi phục; cancel token đánh dấu CANCELLED. Không có API fail() hay luồng tự ghi COMPLETED trong class này. Các guard này không tạo ra một state matrix tổng quát cho mọi cặp enum; ví dụ phase order ngoài điều kiện GROUPING chỉ được giới hạn bởi các check thực có trong code. MainWindow dùng guard Qt nói trên, không đưa events qua controller này. [run_controller.py](../src/otis_culling/workflows/run_controller.py), [test_run_state_strict.py](../tests/integration/test_run_state_strict.py)

## 6. Caches, checkpoint và tái phân loại

### 6.1. Không có một cache key duy nhất

| Cache | Identity, quota và hành vi |
|---|---|
| ThumbnailCache | CacheKey gồm asset_id, canonical source_path, size_bytes,mtime_ns,size, exif_orientation=1, icc_hash="", decoder_version="cm04-v1". SHA-256 của JSON sort_keys tạo tên PNG. RAM LRU 32 MiB, disk tối đa 512 MiB mặc định |
| ThumbnailService | Chỉ size 256/512/1600; đọc header EXIF+ICC để lập key; áp dụng transpose và chuyển ICC sang sRGB khi có thể; source size/mtime đổi sau decode trả SOURCE_CHANGED_DURING_DECODE, không cache |
| AnalysisCheckpointStore | Key theo roots, app version, namespace thuật toán, settings và provider/model identities; rows có payload SHA-256 riêng; chỉ explicit resume/retry mới tái sử dụng |
| group_vectors trong checkpoint DB | PK (source_sha,model), vector little-endian float32, chỉ chấp nhận 128/512/1536 phần tử hữu hạn khi đọc; cap bằng rowid ở ngưỡng khoảng 8192 entries |
| MetricsCache | In-memory OrderedDict, max_items=10000; key frozen asset_id,fingerprint,decoder_version,model_version; get chạm LRU, invalidate theo asset_id. Không được MainWindow/engine hiện tại instantiate |
| moment_cache | `_pixels` lru max 24; `_comparison` lru max 8192; key source gồm path, expected SHA, dev/ino/size/mtime; mỗi lần gọi public đều đọc/hash kiểm nguồn, kể cả cache hit; pair có hướng, params và function identity nằm trong key |
| pixel_identity | `_verified_raster` lru max 512, key path,expected digest,(dev,ino,size,mtime,ctime); uncached path verify file bytes trước decode; lưu digest raster + native size/mode/orientation/color, không lưu full raster trong cache |
| Engine thumbnail | `_make_thumbnail()` tạo PNG max 450 từ RGB đang có; đây không phải một entry mặc định 256 của ThumbnailService |

Nguồn: [thumbnail_cache.py](../src/otis_culling/media/thumbnail_cache.py), [thumbnail_service.py](../src/otis_culling/media/thumbnail_service.py), [metrics_cache.py](../src/otis_culling/storage/metrics_cache.py), [moment_cache.py](../src/otis_culling/culling/moment_cache.py), [pixel_identity.py](../src/otis_culling/culling/pixel_identity.py).

Thumbnail disk put: validate PNG, nhớ RAM, ghi temp cùng root, flush/fsync, os.replace sang tên digest, dọn file theo mtime cũ nhất khi vượt quota. PNG disk hỏng bị xóa và trả miss; disk trim là theo tuổi ghi mtime, không cập nhật mtime mỗi lần get. RAM quota tính bytes PNG nén, không đại diện toàn bộ memory decoded QImage của Qt. Cache mặc định không hash toàn source trên mỗi thumbnail lookup; history/detail bọc bằng xác minh mạnh hơn.

pixel_identity chỉ xét JPG/JPEG/PNG, không RAW, format JPEG/PNG, mode RGB/RGBA/L/LA, 1 frame, tối đa 64 triệu pixels, precision 8 bit, orientation 1–8. Gate đầu yêu cầu phash và color_signature bằng nhau; raster equality còn đòi native channels, alpha, orientation, ICC/rendering metadata tương đương. Không lấy preview giống nhau để kết luận file nguyên bản interchangeable. Tests: [thumbnail_invalidation](../tests/integration/test_thumbnail_invalidation.py), [moment_photometric_cache](../tests/integration/test_moment_photometric_cache.py), [v3_metadata_pixel_duplicates](../tests/integration/test_v3_metadata_pixel_duplicates.py).

### 6.2. Durable checkpoint

`AnalysisCheckpointStore(path,source_root,raw_root,settings,provider_id)` từ chối DB nằm dưới một source root (`CHECKPOINT_INSIDE_SOURCE`). Mở SQLite isolation_level=None, timeout/busy_timeout 5 giây, WAL, synchronous=FULL. Context:

- Root key = SHA-256 của JSON hai roots resolved, qua os.path.normcase.
- Schema namespace `otis-v2-face-group-rank-2`.
- pHash namespace `phash256-dct64x64-16x16-little-v1`.
- App version, provider ID, settings asdict; bỏ destination_root, output_keep_template, output_reject_template, transfer_mode, learn_preferences.
- V3 thêm variant model identity, face parser file identity/fingerprint và pilot model identities.

Đổi analysis key cho cùng root key xóa checkpoints của context cũ trong BEGIN IMMEDIATE; group vectors là cache riêng. Threshold setting thay đổi cũng có thể làm key khác; cơ chế tái phân loại raw evidence dưới đây là con đường khác với retry checkpoint.

| Table checkpoint | Schema |
|---|---|
| checkpoint_contexts | `root_key TEXT PRIMARY KEY, analysis_key TEXT NOT NULL` |
| analysis_checkpoints | `analysis_key TEXT NOT NULL, asset_id TEXT NOT NULL, payload_json TEXT NOT NULL, payload_sha256 TEXT NOT NULL, PRIMARY KEY(analysis_key,asset_id)` |
| group_vectors | `source_sha TEXT, model TEXT, vector BLOB NOT NULL, PRIMARY KEY(source_sha,model)` |

Encode dùng asdict(record), loại `thumbnail_png`, phash thành hex, Path thành str, companions thành list, issues sort; JSON ensure_ascii=False, sort_keys=True, allow_nan=False, separators gọn. Decode kiểm phash đúng 32 bytes; payload hash sai, JSON/type/fields sai hoặc asset ID mismatch trả miss từng ảnh.

Reuse đòi cached.status OK, cùng primary path và fingerprint. V2 còn đòi nguyên family fingerprints/companions bằng nhau; v3 cho phép dùng lại visual metrics của primary chưa đổi, đồng thời cập nhật fingerprint family mới. Same-pass prior khác explicit retry: prior trong streaming có thể dùng lại row OK dù provider vừa báo lỗi, tránh lặp inference vô ích trong cùng pass; explicit checkpoint retry loại các records được đánh dấu retryable. `retryable_analysis()` bao gồm status FAILED/UNREADABLE/UNSUPPORTED, eye_status UNAVAILABLE, hoặc diagnostic bắt đầu FACE_MODEL_ERROR, MODEL_WORKER_, MODEL_PROVIDER_UNAVAILABLE, VARIANT_MODEL_UNAVAILABLE, VARIANT_EVIDENCE_FAILED, MODEL_EMBEDDING_FAILED, MODEL_UNAVAILABLE, IMAGE_READ_FAILED, METRICS_CACHE_STALE_REANALYZE.

Checkpoint không thay cho session catalog, không tự làm completion hợp lệ. Mất checkpoint chỉ khiến phải đo lại; mất hoặc thay source cần tái xác minh. Các test [analysis_checkpoint_retry](../tests/integration/test_analysis_checkpoint_retry.py) bảo vệ retry đúng ảnh hỏng, source đổi cùng size/mtime, provider/context đổi, payload hỏng. [phash_checkpoint_compatibility](../tests/integration/test_phash_checkpoint_compatibility.py) chặn namespace cũ và pHash 64-bit dù payload checksum đúng.

### 6.3. Tái phân loại và preview đã lưu

`CachedReclassifier.reclassify(cached,settings,*,contexts=None,should_cancel=None)` nhận mapping EvidenceContext. Fields của context: model_sha256=None, preprocess_version=None, source_fingerprints=None, source_valid=True, model_valid=True; các methods model_matches/source_matches/matches xác định evidence còn dùng được. `build_reclassification_contexts()` lấy model signatures đã verify và hash lại source families; `source_matches_saved()` và `verified_source_preview()` kiểm toàn family, trong đó preview kiểm trước và sau decode. [reclassify.py](../src/otis_culling/workflows/reclassify.py), [reclassification_evidence.py](../src/otis_culling/workflows/reclassification_evidence.py)

Không diễn giải comment “without decoding or model reload” thành lời hứa không đọc file: v3 regroup có các bước pixel/moment comparison vẫn có thể hash hoặc decode nguồn. Mục tiêu là không tự chạy lại neural inference khi chỉ đủ điều kiện tái dùng raw evidence. Thay source phải bỏ evidence dẫn xuất không còn hợp lệ, gắn yêu cầu reanalysis; thay model/preprocessing phải không dùng face evidence cũ cho quyết định mới. Manual choices vẫn được giữ theo luật review, không dùng việc thiếu evidence để tự xóa override.

HistoryPreviewWorker dùng thumbnail decoder_version `history-verified-v1:<digest>` cho ảnh thường; RAW decode riêng ở size 256. Nếu family stale hoặc đọc lỗi, phát stale(asset_id), không đưa preview mới cạnh số đo cũ như thể cùng một ảnh. Tests [reclassification_evidence](../tests/integration/test_reclassification_evidence.py), [history_evidence_freshness](../tests/ui/test_history_evidence_freshness.py), [reclassification_dispatch_snapshot](../tests/integration/test_reclassification_dispatch_snapshot.py).

## 7. Dữ liệu cục bộ, SQLite và migrations

### 7.1. Đường dẫn runtime

`SessionStore(data_dir: Path | None = None, *, workflow_version: int = 2)` dùng base LOCALAPPDATA, nếu thiếu thì Path.home(). Thư mục dữ liệu mặc định luôn là `%LOCALAPPDATA%\OTIS_CULLING`, không kèm số phiên bản, cho cả workflow 2 lẫn 3; hai workflow dùng tệp catalog và mirror riêng trong cùng thư mục (bảng dưới). Xóa thư mục này là đưa ứng dụng về trạng thái mới cài. Constructor data_dir là override cho catalog/session; entry main không có CLI argparse hoặc biến `OTIS_DATA_DIR` tự đọc. Không tự thêm env override khi tái tạo rồi coi là contract cũ. [app.py](../src/otis_culling/app.py)

| File/directory | Nội dung và authority |
|---|---|
| sessions-v3.db, -wal, -shm | Catalog đang dùng trong launch workflow 3, snapshots, settings và các ledger phụ |
| sessions.db | Catalog workflow 2; chỉ là nguồn snapshot migration khi mở v3 lần đầu trong cùng data directory |
| manual_overrides-v3.json | Compatibility mirror v3; SQLite review_current là authority |
| manual_overrides.json | Mirror v2/nguồn seed mirror v3 |
| settings.json | Legacy settings, dùng để seed ui_settings khi chưa có row; không còn authority sau khi bind SQLite |
| review_actions.db | Ledger cũ để import read-only vào catalog; giữ nguyên migration input |
| analysis-checkpoints.db | Partial metrics và group vectors của analysis worker |
| general-settings.ini | QSettings IniFormat cho giao diện chung; tách khỏi culling settings JSON |
| transfer_journals/ | JSONL, copy/move manifests, lock files, transactions.sqlite3 và index-guard |
| transfer_vault/<tx_id>/ | Bản dự phòng MOVE experimental; giữ lại cả sau commit/restore |
| thumbnails/ | Cache PNG chung mặc định của ThumbnailCache tại `%LOCALAPPDATA%\OTIS_CULLING\thumbnails`, **không tự đi theo SessionStore(data_dir)** |
| models/ | Không bắt buộc. Chỉ dùng khi người dùng tự đặt một Face Landmarker có manifest hợp lệ (tài liệu 04) |

Nếu LOCALAPPDATA thiếu, thumbnail cache dùng tempfile.gettempdir(), khác fallback Path.home() của SessionStore. Caller cung cấp root cache/data riêng có trách nhiệm chọn nơi ngoài source; class ThumbnailCache không nhận danh sách source để tự kiểm mọi override. Checkpoint và transfer preflight có kiểm chồng lấn cụ thể.

Models có các override dành cho phát triển và kiểm thử: `OTIS_CULLING_MODELS, OTIS_CULLING_GROUP_MODE, OTIS_CULLING_FACE_LANDMARKER, OTIS_CULLING_BLINKCNN, OTIS_CULLING_ENABLE_FACE_RESEARCH`; ý nghĩa và pin/hash ở tài liệu 04. Người dùng cuối không cần đặt biến nào: EXE tự tìm thư mục `models` nằm cạnh nó. Không gộp thư mục models, source photos và writable catalog.

### 7.2. Catalog desktop và schema chính

`SessionCatalog(path)` tạo parent nếu cần, SQLite connection isolation_level=None, row_factory=sqlite3.Row, WAL, foreign_keys=ON, busy_timeout=5000. Desktop catalog dùng migrations additive và `ui_migrations`, **không dùng PRAGMA user_version=1 của ProjectRepository**. ReviewHistory dùng chính connection này; các service con join transaction thay vì mở transaction lồng nhau.


`ui_review_current` và `ui_review_history` không nằm trong sơ đồ FK trên: chúng có scope/identity riêng và không khai báo FK cascade tới session_catalog.

| Table | Columns thật |
|---|---|
| session_catalog | `run_id TEXT PK; source_root TEXT nullable; raw_root TEXT nullable; source_mode TEXT NOT NULL; total,kept,rejected INTEGER NOT NULL; created_at_utc TEXT NOT NULL; settings_json TEXT nullable; project_id TEXT nullable; review_count INTEGER NOT NULL DEFAULT 0; review_dirty INTEGER NOT NULL DEFAULT 0` |
| run_photo_snapshots | `run_id TEXT NOT NULL REFERENCES session_catalog(run_id) ON DELETE CASCADE; asset_id TEXT NOT NULL; payload_json TEXT NOT NULL; PK(run_id,asset_id)` |
| ui_settings | `id INTEGER PK CHECK(id=1); payload TEXT NOT NULL` |
| ui_migrations | `name TEXT PRIMARY KEY` |
| ui_review_history | `id INTEGER PRIMARY KEY AUTOINCREMENT; asset_id TEXT NOT NULL; before_json TEXT NOT NULL; after_json TEXT NOT NULL; applied INTEGER NOT NULL DEFAULT 1 CHECK(applied IN(0,1)); batch_id INTEGER; run_id TEXT` |
| ui_review_current | `asset_id TEXT PK; override_json TEXT NOT NULL` |
| v3_verified_review_locks | `asset_id TEXT PK; family_json TEXT NOT NULL; choice INTEGER CHECK(choice IN(0,1))`, choice có thể NULL |
| otis_folder_pins | `path_key TEXT PK; path TEXT NOT NULL` |
| decision_profiles | `id TEXT PK; name TEXT COLLATE NOCASE UNIQUE; version INTEGER; payload TEXT` |
| decision_profile_default | `slot INTEGER PK CHECK(slot=1); profile TEXT; mode TEXT` |
| personal_filter_switch | `slot INTEGER PK CHECK(slot=1); enabled INTEGER NOT NULL` |
| merge_history_v3 | `id INTEGER PK; run_id TEXT REFERENCES session_catalog(run_id) ON DELETE CASCADE; scope TEXT; prior TEXT` |
| vision_review_options | `id INTEGER PK CHECK(id=1); mode TEXT NOT NULL; instructions TEXT NOT NULL` |
| vision_review_events | `id INTEGER PK; run_id TEXT NOT NULL REFERENCES session_catalog(run_id) ON DELETE CASCADE; scene TEXT NOT NULL; frames TEXT NOT NULL; mode,outcome,model_digest TEXT; context TEXT NOT NULL; reply TEXT NOT NULL` |

Hai bảng vision_review ở trên thuộc phiên bản cũ và có thể còn trong catalog đã tạo trước đây.

Nguồn schema: [session_catalog.py](../src/otis_culling/storage/session_catalog.py), [review_controller.py](../src/otis_culling/desktop/review_controller.py), [review_locks.py](../src/otis_culling/storage/review_locks.py), [otis_actions.py](../src/otis_culling/desktop/otis_actions.py), [otis_profiles.py](../src/otis_culling/otis_profiles.py), [merge_review.py](../src/otis_culling/culling/merge_review.py). Tables học gu được liệt kê ở mục 10.

### 7.3. Snapshot JSON của một ảnh

`SessionCatalog._serialize_photo()` lưu:

- asset_id; primary và companions. Mỗi physical member: role JPG/RAW theo root sở hữu, relative POSIX, size_bytes,mtime_ns. Nếu record có source_fingerprint thì thêm `analysis_fingerprint` nguyên vẹn.
- captured_at,timestamp_confidence,media_type,width,height,source_dimensions_known,pair_conflict,is_readable.
- status,workflow_version,eye_status,face_count,face_regions,face_evidence,quality_evidence,diagnostics.
- sharpness,phash_hex,color_signature.
- decision: issues sorted,auto_keep,override,reason_codes,machine_rank,group_id,revision.

Physical path lúc save phải resolve strict và nằm dưới một root; nếu nguồn biến mất, save phiên thất bại. Size/mtime của member wrapper lấy ở thời điểm serialize, nhưng `analysis_fingerprint` vẫn là bằng chứng lúc phân tích, **không tự cập nhật hash để hợp thức hóa quyết định cũ**.

Snapshot không lưu `thumbnail_png` hoặc toàn bộ file source. Tuy nhiên “metadata-only/no photo bytes” trong comment cũ không mô tả đầy đủ dữ liệu v3: face_evidence có eye crop JPEG base64 tối đa 156×64, face/region pixel signatures; quality_evidence.variant_observation có frame 32×32×4 base64, embedding vectors có thể nằm trong evidence/cache. Đây là dữ liệu dẫn xuất có liên hệ nội dung ảnh và phải được giữ đúng khi migration. [subject_measurements.py](../src/otis_culling/models/subject_measurements.py), [variant_landmarks.py](../src/otis_culling/models/variant_landmarks.py)

### 7.4. Atomicity, revisions và counters

`atomic_write(db)` nếu đang trong transaction thì yield vào transaction owner; nếu chưa thì BEGIN IMMEDIATE, commit khi thành công, rollback với BaseException. Nó không tạo savepoint. Caller không được nuốt exception của inner operation rồi giả định inner đã tự rollback. [transactions.py](../src/otis_culling/storage/transactions.py)

`record_run()` tạo UUID run mới, settings snapshot được validate, tính counts, serialize mọi ảnh trước khi transaction insert. Project ID lấy từ phiên gần nhất có cùng exact root pair hoặc dùng run_id mới. `load_run_snapshot()` trả `(SessionEntry,tuple[PhotoAnalysis,...],core.CullingSettings|None)` trong cùng transaction. SessionEntry gồm run_id,source_root,raw_root,source_mode,total,kept,rejected,created_at_utc, review_count=0.

`update_decisions(run_id,records,*,expected_revisions=None,manual_review=False,manual_asset_ids=None,persist_analysis=False,persist_retouch=False)`:

- Không cho manual_review và persist_analysis cùng True.
- Mọi asset phải có snapshot; expected_revisions khi được cung cấp phải khớp từng photo revision.
- Tính old/new disposition rồi update cả payload và kept/rejected/review_count delta trong cùng transaction.
- manual_review chỉ sửa decision và quan hệ burst được cho phép; persist_analysis mới sửa metrics/evidence/status. persist_retouch chỉ mở whitelist fields kế hoạch ghép.
- Chỉ explicit manual assets có revision tăng đúng 1 mới đưa vào manual_changes; từ đó learning observer chạy trong chính transaction này.
- Giữ primary/companion analysis fingerprints ban đầu kể cả khi persist_analysis vô hiệu evidence cũ.

kept/rejected/review_count đếm từng logical asset một lần. Tổng ba số có thể nhỏ hơn total vì technical/source/pending không nhất thiết thuộc ba disposition đó; không lấy số issue tags cộng lại để suy tổng lỗi.

Review-count migrations thêm review_count/review_dirty/settings_json/project_id khi thiếu, index root pair, gán project_id cũ theo min(run_id) cùng root pair. Triggers INSERT/UPDATE/DELETE snapshots và thay settings_json đặt review_dirty=1. Markers gồm `session_catalog_unreadable_counts_v1`, `session_catalog_review_dispositions_v3`; recount chỉ thay totals khi payload hợp lệ và đủ số rows bằng total. Snapshot hỏng/summary-only giữ totals cũ, clear dirty để không lặp vô hạn; lần sửa tiếp theo lại đánh dấu dirty.

Migration `named_single_clean_duplicate_sets_v1` chỉ nâng cấp complete duplicate sets có duplicate_count đúng và original_auto_keep; resolve_set và update snapshots atomically, không tạo manual learning observations. Run không load được khiến marker hoàn tất chưa được ghi. [session_catalog.py](../src/otis_culling/storage/session_catalog.py)

### 7.5. Di chuyển từ dữ liệu cũ

`catalog_for_workflow(directory,3)` nếu chưa có sessions-v3.db thì dùng SQLite backup API từ sessions.db mở mode=ro. Backup bao gồm committed WAL pages, target chuyển journal_mode=DELETE trước publish. Temp cùng directory, Windows os.rename không overwrite; POSIX os.link không overwrite; nếu có người khác tạo đích trước thì giữ đích đã có. Không mở executable v2 để thực hiện migration.

`manual_mirror_for_workflow()` seed manual_overrides-v3.json bằng bytes file cũ hoặc `{}`, một lần. `ReviewHistory.import_previous(review_actions.db)` mở DB cũ read-only, import event IDs, applied cursor, batch IDs và current overrides trong transaction; marker `review_actions_to_sessions_v1` ngăn lặp. `import_legacy()` chỉ thêm IDs chưa có ui_review_current và chưa có history. Giá trị NULL durable do Undo không bị JSON cũ hồi sinh. `SessionStore.bind_settings()` seed ui_settings từ JSON một lần; migration không xóa migration inputs. [workflow_catalog.py](../src/otis_culling/storage/workflow_catalog.py), [review_controller.py](../src/otis_culling/desktop/review_controller.py)

### 7.6. ProjectRepository độc lập

`ProjectRepository.open(db_path)` dùng WAL, FK ON, busy_timeout5000, sqlite isolation_level=None. Chỉ chấp nhận user_version 0 hoặc 1. Version 0 thực thi [0001.sql](../src/otis_culling/storage/migrations/0001.sql) trong BEGIN IMMEDIATE, ghi schema_meta và user_version1 trong cùng commit; version>1 phát UNSUPPORTED_DB_SCHEMA, migration không committed phát SCHEMA_MIGRATION_NOT_COMMITTED.

Schema này gồm projects(project_id,name,settings_json,created_at_utc,updated_at_utc); source_roots(root_id,project_id,canonical_path,kind,scan_recursively); runs(run_id,project_id, generation=1,state,settings_json, revision=0,timestamps); photo_assets(asset_id,root_id,relative_path,normalized_rel,source_path,media_type); run_assets PK(run_id,asset_id); decisions PK(run_id,asset_id) với auto/manual/effective,issue_tags_json,reasons_json,revision,timestamp; decision_history(event_id,run_id,asset_id,before_json,after_json,run_revision,timestamp); legacy_imports PK(run_id,legacy_sha256). FK decisions/history trỏ cặp run_assets; source root unique(project_id,canonical_path,kind); photo_assets unique(root_id,normalized_rel,media_type). Không có photo_metrics/asset_families/transfer_transactions như DDL đề xuất cũ.

`create_run()` kiểm roots tồn tại, ID không xung đột, validate settings, tạo SOURCE_PREVIEW_READY revision0. `register_asset()` kiểm path tương đối và canonical nằm đúng root của project, không thêm cùng ID khác path hoặc normalized relative collision. `store_decision(record,expected_revision)` từ chối stale revision, asset ngoài run, manual PENDING; ghi decision, event và tăng run revision một lần atomically.

`domain.DecisionService.override_many()` dùng một run revision mới cho cả batch, before/after chứa toàn bộ auto/manual/issues/reasons; review_actions bổ sung action_id,run_id,before_json,after_json,applied,timestamp. Undo/redo ở họ này phục hồi full decision payload, khác ledger boolean của desktop. `SettingsController` mở draft, lưu expected run revision, validate từng thay đổi, commit settings_json+revision, discard/reset chỉ thay draft. `migrate_legacy_overrides()` import JSON bool hợp lệ theo SHA-256 input, skip unknown/already-manual, giữ byte gốc. Tests: [sqlite_session_and_json_migration](../tests/integration/test_sqlite_session_and_json_migration.py), [settings_sqlite_transaction](../tests/integration/test_settings_sqlite_transaction.py).

## 8. Manual review, undo/redo và reopen

### 8.1. Commit review trên desktop

`ReviewHistory.record_many(changes,*,run_id=None,legacy_asset_ids=None)` nhận `ReviewChange = tuple[asset_id, before(bool|None), after(bool)]`, batch phải không rỗng, ID không trùng. Trong transaction: cấp batch_id=max+1, bỏ redo branch đủ scope, insert events và upsert ui_review_current. Undo chọn batch applied mới nhất; redo chọn batch unapplied cũ nhất. Run-less legacy batch chỉ eligible nếu **toàn bộ batch** hiện diện trong legacy_asset_ids; không lấy một phần batch từ album khác.

MainWindow `_commit_review()` mở atomic_write, thực hiện ledger operation, stage copies của PhotoDecision, tăng revision, resolve related choices/đại diện, ghi verified review locks, điều chỉnh retouch plan, update catalog với expected revisions. Chỉ sau commit mới thay model Qt, refresh counters/filter và ghi JSON mirror. Nếu catalog, SQLite hoặc source attestation lỗi, return0 và UI giữ trạng thái cũ; ledger cũng rollback. Đây là điểm cần giữ khi rewrite batch review, không cập nhật nửa selection trước khi biết DB commit. [app.py](../src/otis_culling/app.py)

`SessionStore.save_overrides()` mirror ghi temp+fsync+replace. Mirror failure đặt LEGACY_JSON_MIRROR_FAILED, **không rollback quyết định SQLite đã durable**. Load_override khi đã bind ReviewHistory luôn đọc ui_review_current, không đọc mirror để phủ định quyết định mới. Tests [transactional_review_settings](../tests/ui/test_transactional_review_settings.py), [catalog_review_undo_bulk](../tests/integration/test_catalog_review_undo_bulk.py), [json_mirror_failure_safe](../tests/integration/test_json_mirror_failure_safe.py).

### 8.2. Review locks v3

Không đủ an toàn để áp override từ asset ID trần sau rescan. `ReviewLocks` dùng family gồm primary đứng đầu, companions sort, mỗi member là `(exact root,relative POSIX,SHA-256)`; thiếu hash/relative hoặc folded path trùng thì không tạo family lock.

Explicit review ghi v3_verified_review_locks trong transaction. Nếu người dùng chọn card PENDING trước khi worker có fingerprints, `remember_review_lock()` có thể hash source family tại click để attestation. Khi companion mới xuất hiện muộn, explicit lock được giữ nếu primary không đổi và mọi member đã biết là subset của family mới; member cũ bị thay hoặc mất làm lock không còn hợp lệ. Explicit NULL do undo được giữ để chặn phục hồi sai.

Fallback historical locks đọc snapshot mới nhất theo exact primary path. Workflow3 chỉ lấy snapshots có explicit ui_review_history, tránh coi cached override là review mới. Đòi cùng toàn family hash, status OK, không pair_conflict, đúng case, không có tên casefold mơ hồ trên từng directory; current override của old ID không mâu thuẫn với snapshot. `restore_scan_choice()` còn xóa override có thể đi theo checkpoint nếu ledger hiện hành không xác nhận. [review_locks.py](../src/otis_culling/storage/review_locks.py), [test_v3_legacy_review_locks.py](../tests/integration/test_v3_legacy_review_locks.py)

### 8.3. History và relink

`load_run()` dựng path từ root hiện tại + relative đã lưu, giữ asset ID và analysis fingerprints, thumbnail rỗng rồi hydrate qua worker. Reopen snapshot không cần decode toàn ảnh ngay để phục hồi decisions/metrics. Thiếu root hoặc file không cho phép tự sửa dữ liệu cũ; UI trình bày vấn đề và chặn nhóm transfer stale.

`relink(run_id,*,jpg_root=None,raw_root=None)` kiểm mọi proposed root là directory không symlink/junction, resolve strict. Mọi primary/companion phải tồn tại, nằm trong root, size và mtime_ns đúng; khi có analysis_fingerprint phải hash đủ và khớp toàn dict. Sau khi **toàn bộ** members qua kiểm tra mới update hai root paths. Không copy, không rename ảnh, không tính lại quyết định. Snapshot cũ chỉ có stat có kiểm tra yếu hơn; lack source evidence vẫn bị transfer bind từ chối.

`forget(run_id)` xóa session metadata và FK-dependent snapshots/votes, refresh legacy preference profile. Không xóa nguồn; ui_review_history/current không có FK cascade nên không được hứa rằng “quên phiên” cũng xóa toàn bộ mọi review ledger toàn ứng dụng.

Settings apply có transaction khác: verify/reclassify trên snapshots, tăng photo revisions kể cả KEEP không đổi; so lại global prior_settings để chống dialog stale, so lại run roots để chống concurrent relink; lưu global ui_settings, run settings và reclassified rows cùng transaction. Đổi recursive scope yêu cầu worker idle và bắt đầu source preview/scan mới thay vì sửa phạm vi lịch sử. Tests [session_snapshot_relink](../tests/integration/test_session_snapshot_relink.py), [review_ledger_migration](../tests/integration/test_review_ledger_migration.py), [settings_concurrent_relink](../tests/ui/test_settings_concurrent_relink.py), [reclassification_snapshot_persistence](../tests/integration/test_reclassification_snapshot_persistence.py).

## 9. Transfer: kế hoạch bất biến, COPY có kiểm chứng và recovery có bằng chứng

### 9.1. Gate thực tế của bản bản hiện tại

Có ba sự thật độc lập: `CullingSettings.transfer_mode` mặc định là `"MOVE"`; hộp thoại desktop **từ chối thực thi MOVE**; lớp `MoveService` có triển khai recoverable MOVE để thử nghiệm có opt-in. Không được suy diễn việc có class MOVE, nút lựa chọn hoặc test fault injection thành tính năng MOVE đã mở cho người dùng.

`GalleryActions._has_saved_run()` yêu cầu phiên phân tích đã hoàn thành, có ID trong catalog và có nguồn đang mở. Gate idle chặn trong khi đóng app, refresh nguồn hoặc có worker hoạt động. Counter transfer lấy `record_outcome(record)`, không lấy thẳng `decision.is_kept`: target KEEP chỉ nhận `True`, REJECT chỉ nhận `False`; `None` không được chuyển. Nhóm target có asset stale từ kiểm tra lịch sử hoặc marker `METRICS_CACHE_STALE_REANALYZE` sẽ bị chặn. Mỗi lần mở hộp thoại, `records_provider` đọc lại snapshot của phiên đã lưu; provider cũng xác nhận run hiện hành, trạng thái hoàn thành, cặp root và source mode vẫn giống lúc mở.

Preview MOVE trả về thông báo khóa. API tiện ích `commit_physical_move(plan, confirmation=None)` luôn trả `MoveOutcome(status="MOVE_DISABLED", diagnostic="RECOVERABLE_MOVE_NOT_VERIFIED", tx_id=...)`. Không đổi gate này trong một bản viết lại tương đương; muốn mở MOVE phải là yêu cầu sản phẩm và đợt kiểm chứng mới. [otis_actions.py](../src/otis_culling/desktop/otis_actions.py), [transfer_dialog.py](../src/otis_culling/desktop/transfer_dialog.py), [move_transaction.py](../src/otis_culling/transfers/move_transaction.py), [test_transfer_confirm_and_noop.py](../tests/ui/test_transfer_confirm_and_noop.py)

### 9.2. Hợp đồng dữ liệu transfer

| Type / field | Kiểu và ý nghĩa |
|---|---|
| `transfers.plan.PlannedMember` | Frozen: `source_path: Path`, `destination_path: Path`, `relative_path: str`, `size_bytes: int`, `mtime_ns: int`, `sha256_hex: str`; `file_id: tuple[int,int] \| None = None`. File ID là device/inode hoặc định danh tương đương do stat trên platform cung cấp. |
| `TransferPlan` | Frozen: `tx_id: str`, `source_root: Path`, `dest_root: Path`, `members: tuple[PlannedMember,...]`; `mode="COPY"`, `restore_subset=False`, `run_id=None`, `decisions=()`. |
| `DecisionSnapshot` | Tương thích tuple cũ `(asset_id, revision, group_id)` và tuple mới `(asset_id, revision, group_id, outcome_bool)`. Tuple mới khóa cả revision lẫn KEEP/REJECT thực tế tại preview. |
| `MultiRootTransferPlan` | Frozen: tx ID, source root, RAW root, destination root, tuple child plans, tuple members; `mode="COPY"`, optional run ID, decision snapshots. |
| `CopyOutcome` | tx ID, status, tuple relative paths đã copy, diagnostic tùy chọn. Kết quả partial vẫn liệt kê các publication đã xảy ra. |
| `MoveOutcome` | Mặc định status `MOVE_DISABLED`, diagnostic `RECOVERABLE_MOVE_NOT_VERIFIED`, tx ID rỗng. |
| `RecoveryInspection` | status, các destination members đã xác minh, diagnostics, `safe_to_delete_original=False`. Inspection không cấp quyền xóa. |

Không nhập nhằng `transfers.plan.PlannedMember` với class cùng tên ở planner tổ chức album (§9.9): planner tổ chức chứa run/root/family IDs và vị trí đích dự kiến, không phải transaction sẵn sàng ghi file. [plan.py](../src/otis_culling/transfers/plan.py), [multi_root_copy.py](../src/otis_culling/transfers/multi_root_copy.py), [recovery.py](../src/otis_culling/transfers/recovery.py)

### 9.3. Preview không tạo file, không chiếm chỗ và không cho ghi đè

`prepare_copy_plan()` là preflight đọc nguồn. Nó xác minh roots, lập family đầy đủ, kiểm tên đích, collision, quyền directory và dung lượng, rồi hash nguồn để tạo kế hoạch bất biến. Preview không tạo destination directory, temporary file, journal hay reservation. Vì filesystem có thể đổi sau preview, commit phải chạy lại các kiểm tra; preview thành công không bảo đảm commit chắc chắn thành công.

Các ràng buộc cần giữ:

- Source phải tồn tại và là directory. Resolve strict; symlink/junction/reparse point trên đường dẫn nguồn hoặc các ancestor bị từ chối. Destination tuyệt đối, resolve không yêu cầu đã tồn tại; cấm destination bằng hoặc nằm trong source, và cấm source nằm trong destination.
- Relative path không rỗng, không absolute/anchor, không `..`; file phải resolve nằm trong root và là regular file. Tên thành phần Windows cấm control characters, `<>:"|?*`, tên thiết bị CON/PRN/AUX/NUL/COM1…9/LPT1…9; không nhận tên có khoảng trắng hoặc dấu chấm đầu/cuối theo phép `name.strip(" .")`.
- Một ảnh chọn kéo theo mọi companion cùng directory, cùng stem không phân biệt hoa thường với các extension JPG/JPEG, CR2/CR3/NEF/ARW/DNG/RAF và XMP. Family mới xuất hiện sau preview phải làm commit thất bại.
- Đích đã tồn tại, đích là link, tên trùng theo casefold với sibling hiện hữu hoặc hai members của chính kế hoạch trùng casefold đều chặn toàn kế hoạch. **Domain enum có SKIP và RENAME_NEW nhưng desktop COPY hiện không bỏ qua hoặc đổi tên tự động.** Hành vi thật là abort collision và không ghi đè.
- Kiểm dung lượng dựa trên ancestor gần nhất đã tồn tại và tổng bytes cần copy. Trên Windows còn mở directory handle với quyền tạo file/subdirectory để kiểm ACL, nhưng không tạo probe file trong preview.
- Mỗi source được SHA-256 theo block 1 MiB; size, mtime_ns và file ID trước/sau đọc phải giữ nguyên. Hash nằm trong plan; không dùng riêng mtime làm bảo đảm dữ liệu.

Khi có RAW root riêng, `prepare_dual_root_copy()` yêu cầu hai nguồn không bằng nhau, không lồng nhau, không giao với đích. Nó gán từng physical member đúng owner root, tạo child plans vào `destination/JPG` và `destination/RAW`, và kiểm tổng dung lượng. Root thứ hai đang rỗng vẫn nằm trong phạm vi kiểm family ở commit: thêm RAW sau preview phải bị bắt trước khi JPG đầu tiên được copy.

Khi destination textbox là parent theo settings, `render_output_name()` triển khai template chứa bắt buộc `{tên gốc}`, có thể có `{ngày}` theo múi giờ Việt Nam UTC+7, dạng `dd.MM.YYYY`. Unknown braces, tên đường dẫn không an toàn, `..`, tên quá 255 UTF-16 code units đều bị chặn. Trường không dùng settings được hiểu là destination đầy đủ. [preflight.py](../src/otis_culling/transfers/preflight.py), [plan.py](../src/otis_culling/transfers/plan.py), [multi_root_copy.py](../src/otis_culling/transfers/multi_root_copy.py), [test_transfer_plan_preflight.py](../tests/unit/test_transfer_plan_preflight.py), [test_dual_root_copy_family.py](../tests/integration/test_dual_root_copy_family.py), [test_transfer_output_settings.py](../tests/ui/test_transfer_output_settings.py)

`bind_decisions()` nối plan filesystem với analysis đã lưu. Tập các path có `source_fingerprints` của records chọn phải **bằng đúng** tập members trong plan, không chỉ là tập con; size/mtime/hash phải khớp từng member. Thiếu evidence sinh `SOURCE_EVIDENCE_MISSING_REANALYZE`; family mở rộng chưa được phân tích sinh `FAMILY_CHANGED_REANALYZE`; bytes không khớp sinh `SOURCE_CHANGED_REANALYZE`. Nó ghi run ID và decision snapshots xuống cả parent/children.

Trước và sau hộp xác nhận mặc định No, `_decision_matches()` đọc lại catalog và xác nhận đúng plan object, destination, target, run và decision binding. Đổi mode/target/destination làm mất preview cũ. Không có ảnh target hợp lệ thì không tạo kế hoạch thực thi. Confirmation gắn với **kế hoạch cụ thể**, không phải một cờ đồng ý vĩnh viễn cho mọi lần copy. [transfer_dialog.py](../src/otis_culling/desktop/transfer_dialog.py), [test_transfer_undo_gate.py](../tests/ui/test_transfer_undo_gate.py)

### 9.4. COPY: publish từng file sau kiểm chứng, không rollback toàn album

`VerifiedCopyService(journal_root, fault_hook=None, internal=False)` có `pending(plan, resume=...)` và `commit(...)`. Public plan phải là COPY, có member, tx ID hợp lệ theo `[a-zA-Z0-9_-]{1,120}`, roots canonical không đổi và journal không nằm trong nguồn. New commit không nhận tx đã có events; resume cần manifest đã lưu khớp chính xác plan yêu cầu. Các child transactions nội bộ dùng `internal=True`.

`pending()` kiểm lại toàn family, path của destination phải đúng `dest_root / relative_path`, file ID nguồn còn khớp nếu plan đã lưu. Nó đọc journal để tách những destination đã được transaction sở hữu khỏi members chưa publish. Với member đã sở hữu, destination phải còn cùng file ID **và** cùng hash; không nhận một file khác có bytes giống hệt. Mọi nguồn vẫn phải giữ size/mtime/hash; nguồn đổi thì không tiếp tục copy phần còn lại. Tên journal ngoài plan hoặc PUBLISHED trùng lặp đều bị từ chối.

```mermaid
flowchart TD
    A["Plan đã xác nhận"] --> B["Preflight toàn bộ và khóa transaction"]
    B --> C["Lưu copy manifest"]
    C --> D["PREPARED"]
    D --> E["Ghi temporary, hash, fsync"]
    E --> F["TEMP_VERIFIED"]
    F --> G["Publish không ghi đè"]
    G --> H["PUBLISHED với file ID"]
    H --> I["Read-back hash, ITEM_VERIFIED"]
    I --> J{"Còn member?"}
    J -->|Có| E
    J -->|Không| K["Xác minh toàn destination"]
    K --> L["COMMITTED"]
    E --> M["ABORTED hoặc PARTIAL"]
    G --> M
    I --> M
```

Manifest `<tx_id>.copy-plan.json` có envelope `plan` và checksum SHA-256 của canonical JSON. Body version 1 chứa tx/run/decision bindings, source/destination/RAW roots, children và từng member relative path, SHA-256, mtime, size, file ID. Loader kiểm version, tx IDs, roots cho phép, child IDs không trùng, members không rỗng, relative path POSIX không anchor/`..`/colon, collision casefold, digest đúng 64 hex thường, size/mtime không âm. Manifest được publish không ghi đè trước lần ghi ảnh đầu tiên.

Với mỗi member chưa publish:

1. Tạo staging output thuộc transaction ở directory đích. Copy từng block 1 MiB, cập nhật hash, flush và fsync.
2. Kiểm digest/size của bytes đã ghi; ghi journal `TEMP_VERIFIED`.
3. Publish không thay thế file đang có. Ghi nhận member vào outcome ngay sau publication để lỗi sau rename vẫn báo PARTIAL đúng.
4. Xác nhận named entry hiện trỏ đúng file object đang giữ, rồi journal `PUBLISHED` kèm file ID.
5. Đọc kiểm bytes đích, journal `ITEM_VERIFIED`. Sau member cuối, giữ các destination directories và xác minh tất cả file ID/hash rồi mới journal `COMMITTED`.

Lỗi trước publication trả ABORTED; có bất kỳ publication thì PARTIAL. Resume gặp nguồn/đích/manifests xung đột trả `CONFLICT_NEEDS_USER`. Không xóa ảnh gốc trong COPY. Không xóa những destination đã publish thành công để giả lập tính nguyên tử toàn album; tính nguyên tử ở ranh giới publish **một file**. Bytes được bảo toàn, nhưng code không gọi `copystat()`: không hứa timestamp filesystem hoặc mọi metadata ngoài nội dung file giữ nguyên.

Nếu crash xảy ra sau rename nhưng trước journal PUBLISHED, file đích đã tồn tại song chưa có bằng chứng ownership bền vững. Recovery phải báo conflict, kể cả bytes khớp. Không tự nhận file đó là của mình.

Multi-root COPY giữ khóa parent và children theo thứ tự ổn định, preflight **mọi** child trước lần ghi đầu tiên, lưu manifest parent, ghi PREPARED với child IDs, chạy child publication rồi kiểm tất cả đích trước COMMITTED parent. Child thất bại làm parent PARTIAL nếu đã có publication; nó không được bỏ qua RAW root và báo thành công JPG. [copy_transaction.py](../src/otis_culling/transfers/copy_transaction.py), [copy_manifest.py](../src/otis_culling/transfers/copy_manifest.py), [multi_root_copy.py](../src/otis_culling/transfers/multi_root_copy.py), [test_verified_copy_atomic.py](../tests/integration/test_verified_copy_atomic.py), [test_copy_fault_checkpoints.py](../tests/integration/test_copy_fault_checkpoints.py)

### 9.5. Handles, journal và trạng thái bền vững

Trên Windows, `windows_locks.py` dùng `CreateFileW` và `OPEN_REPARSE_POINT`, không coi kiểm path trước đó là đủ. `pin_directories()` giữ handles các ancestors để ngăn rename/delete và kiểm lại reparse. Staging là file exclusive CREATE_NEW, tên `.otis-culling-tx-<uuid>.tmp`, delete-on-close, chỉ chia sẻ đọc. Cùng file handle được giữ qua write/verify/rename. Rename qua `SetFileInformationByHandle(FileRenameInfo)` không thay đích có sẵn; tắt delete-on-close cho object đã publish. Process chết trước publication để kernel dọn đúng temp sở hữu. Trên POSIX, staging dùng exclusive create, publish bằng hardlink không ghi đè rồi unlink tên temp.

`verified_handle()` mở một file đã biết, kiểm regular file, size/file ID/mtime/hash, giữ handle không cho writer/deleter khác chen vào. Với MOVE thử nghiệm, xóa qua chính handle đã kiểm; không hash một path rồi xóa một object khác cùng tên sau race. Transaction lock là file `<tx_id>.lock`, dùng msvcrt byte locking trên Windows hoặc fcntl trên POSIX, tự nhả khi process chết.

Journal authoritative là `<tx_id>.jsonl`; mỗi record có `seq`, `at`, `stage`, `member`, `extra`. Append UTF-8 một JSON + newline, flush/fsync **trước** update SQLite index. Reader đòi seq liên tục từ 1, stage là string và newline đúng. Torn final tail được nhận diện riêng, mang valid prefix; JSON hỏng giữa file không được bỏ qua. JSON hoàn chỉnh nhưng thiếu newline cũng không được coi đã flush thành event hợp lệ.

Terminal stages gồm COMMITTED, MOVE_COMMITTED, RESTORED, ORIGINALS_RECOVERED, ORIGINALS_RECOVERED_DEGRADED. `latest_event()` chiếu trường hợp lịch sử có PARTIAL/ABORTED ghi sau terminal đã bền vững thành terminal trước đó, đồng thời giữ last sequence; không sửa log lịch sử.

`transactions.sqlite3` chỉ là index suy ra: table `transactions(tx_id TEXT PRIMARY KEY, seq INTEGER NOT NULL, stage TEXT NOT NULL)`. Index write có guard lock, upsert theo max seq. Có thể tái dựng từ mọi JSONL đọc được. Nếu SQLite CORRUPT/NOTADB hoặc thiếu table, code cách ly bytes DB và sidecars sang tên `.corrupt-<uuid>`, dựng lại qua temp và replace. Lỗi index sau terminal đã fsync không được biến giao dịch thành chưa commit hoặc xóa đích; JSONL thắng index. Lỗi index ở bước nonterminal có thể dừng việc tiến tiếp.

Copy manifest + JSONL và MOVE manifest + JSONL là nguồn recovery; catalog của phiên không phải transaction authority. Không được suy ra quyền xóa nguồn từ counter, checkbox hoặc status index riêng lẻ. [windows_locks.py](../src/otis_culling/transfers/windows_locks.py), [journal.py](../src/otis_culling/transfers/journal.py), [test_transfer_safety_boundaries.py](../tests/integration/test_transfer_safety_boundaries.py), [test_transfer_independent_findings.py](../tests/integration/test_transfer_independent_findings.py)

### 9.6. Cancellation và retry thực tế

Analysis có cooperative cancellation; COPY hiện **không có cancellation token trong vòng ghi file**. Khi `CopyWorker` chạy, các controls kể cả Cancel bị khóa, reject/close hộp thoại bị bỏ qua. MainWindow đóng app thì requestInterruption và chờ thread; requestInterruption đơn thuần không khiến `VerifiedCopyService` dừng giữa copy. AI viết lại không được thêm mô tả “Cancel dừng copy an toàn ngay” vào sản phẩm nếu chưa triển khai hợp đồng mới.

Retry COPY là resume transaction đã lưu, có preview và xác nhận mới, kiểm owned destinations, toàn nguồn/family và mọi destination pending; không copy lại members đã có publication bền vững hợp lệ. Không có blind retry ghi đè. Nếu source/destination thay đổi, UI trả conflict cần xử lý. `_ResultWorker` chỉ publish terminal result sau thread finished để controls không mở khi I/O còn chạy. [transfer_dialog.py](../src/otis_culling/desktop/transfer_dialog.py), [test_transfer_close_lifecycle.py](../tests/ui/test_transfer_close_lifecycle.py), [test_transfer_recovery_workflow.py](../tests/ui/test_transfer_recovery_workflow.py)

### 9.7. MOVE thử nghiệm và recovery thật sự có thể gọi

`MoveService(journal_root, vault_root, experimental_enabled=False, fault_hook=None)` mặc định khóa commit. Muốn commit phải đồng thời có `experimental_enabled=True` và confirmation ID đúng tx ID. Plan mode MOVE, tx ID theo giới hạn 80 ký tự, nonempty, roots hợp lệ, không collision. Journal/vault không được giao hoặc lồng vào source/destination theo các kiểm tra overlap; dung lượng tính cả backup vault. Nếu destination và vault cùng volume, cần tổng dung lượng tương đương **hai bản** dữ liệu, không chỉ một.

MOVE manifest `<tx_id>.plan.json` version 2, loader nhận version 1/2, lưu nguồn/đích/vault, run/decisions và các members/fingerprints. File được tạo exclusive và fsync trước mọi xóa nguồn. Chuỗi commit:

```mermaid
flowchart TD
    A["MOVE_PREPARED"] --> B["COPY đích nội bộ"]
    B --> C["DESTINATION_VERIFIED"]
    C --> D["COPY recovery vault"]
    D --> E["RECOVERY_VAULT_VERIFIED"]
    E --> F["Giữ handles: nguồn, đích, vault"]
    F --> G["Kiểm family lần cuối"]
    G --> H["SOURCE_REMOVE_INTENT fsync"]
    H --> I["Xóa qua verified source handle"]
    I --> J["SOURCE_REMOVED"]
    J --> K{"Còn nguồn?"}
    K -->|Có| H
    K -->|Không| L["MOVE_COMMITTED; giữ vault"]
    F --> M["PARTIAL; recovery khôi phục nguồn"]
    I --> M
```

MOVE dùng internal COPY để tạo đích và vault, xác minh backup của **mọi** member, rồi giữ các handles cần thiết. Trước source removal còn kiểm lại family; thêm companion muộn phải chặn. Mỗi nguồn cần durable SOURCE_REMOVE_INTENT trước thao tác delete, và SOURCE_REMOVED sau. Lỗi trả PARTIAL; không đi tiếp bỏ qua lỗi.

Dù commit MOVE bị khóa mặc định, inventory/recovery/rollback của giao dịch đã tồn tại vẫn có đường UI gọi được. Inventory không sửa ảnh: public COPY chưa COMMITTED thành COPY_INTERRUPTED; manifest hỏng thành CONFLICT_NEEDS_USER; legacy journal pending không manifest thành LEGACY_REVIEW_REQUIRED. Child transactions được ẩn dựa trên liên kết parent/internal flag, không chỉ dựa vào tiền tố tx ID.

UI hiển thị plan/state rồi hỏi xác nhận mặc định No. Sau Yes nó đọc inventory lại; tuple plan/state phải còn giống preview. `recover_one()` cần confirmation tx ID và `expected_plan`; load manifest từ đĩa phải bằng chính plan đã duyệt.

**Recovery MOVE không tiếp tục xóa nguồn theo chiều tiến.** Nó khôi phục các originals thiếu hoặc hoàn tất rollback đã có ý định bền vững. `_restore_originals()` ưu tiên toàn bộ vault đã kiểm chứng; nếu đường thường không dùng được vault có thể dùng toàn bộ destination đã kiểm chứng, không tùy tiện trộn các file chưa xác minh. Original đang có phải cùng hash; original vắng chỉ được phục hồi tự động khi có SOURCE_REMOVE_INTENT bền vững. Thiếu nguồn không có intent là `UNEXPLAINED_MISSING_ORIGINAL`. Phục hồi dùng internal COPY với `restore_subset=True`; sau đó kiểm lại mọi originals và journal ORIGINALS_RECOVERED. Đích vẫn giữ lại.

Recovery suy giảm chỉ dành cho **torn final tail** có prefix chứng minh vault verified và source removal intent, chưa COMMITTED/recovered/rollback. Nó khôi phục từ vault đã kiểm, giữ nguyên log gốc bị torn, ghi journal recovery riêng kèm SHA của journal gốc. Interior damage, vault hỏng hoặc prefix không đủ bằng chứng đều bị từ chối.

Rollback cần confirmation và stored MOVE plan khớp, state MOVE_COMMITTED hoặc ROLLBACK_PENDING. Destination được kiểm ownership bằng file ID và hash; file thay thế bằng bytes giống hệt vẫn không được xóa. Khôi phục originals trước; giữ và kiểm originals/destinations rồi journal DESTINATION_REMOVE_INTENT, delete bằng handle, DESTINATION_REMOVED; cuối cùng RESTORED. Destination đã thiếu chỉ hợp lệ nếu có durable removal intent tương ứng. Vault được giữ lại; không tự dọn chứng cứ. [move_transaction.py](../src/otis_culling/transfers/move_transaction.py), [test_move_recovery_fault_matrix.py](../tests/integration/test_move_recovery_fault_matrix.py), [test_transfer_review_recovery.py](../tests/integration/test_transfer_review_recovery.py)

### 9.8. Phạm vi bằng chứng an toàn

Test có fault hooks trước/sau publication, process exit thật, journal/index failure, directory pinning, nguồn đổi sau backup, đích bị thay bằng bytes bằng nhau, thêm RAW muộn và restart rollback. Chúng giúp khóa hành vi của code; không tương đương một chứng nhận mọi filesystem, removable drive, mất điện hay ổ hỏng.

Test cross-volume native phụ thuộc biến `OTIS_CULLING_TEST_SECOND_VOLUME_TEMP` trỏ volume thứ hai. Nếu môi trường không cung cấp, case này bị skip; không thay bằng hai folders cùng ổ rồi tuyên bố đã kiểm cross-volume. Các con số pass/skip của lần kiểm thử gần nhất nằm trong [05 — build và kiểm thử](05_BUILD_KIEM_THU_VA_TAI_TAO.md). Test exact boundaries đáng giữ: `test_terminal_jsonl_wins_after_index_failure`, `test_missing_source_without_durable_removal_intent_is_preserved`, `test_real_copy_process_exit_respects_durable_publication`, `test_torn_tail_restores_only_from_verified_vault_and_preserves_evidence`. [test_transfer_independent_findings.py](../tests/integration/test_transfer_independent_findings.py), [test_transfer_review_recovery.py](../tests/integration/test_transfer_review_recovery.py)

### 9.9. Tổ chức nhiều phiên: planner tách biệt giao dịch vật lý

`OrganizationMode` có MERGE, SPLIT_SESSIONS, SPLIT_MEDIA. `FamilyMember` giữ root ID, relative path, media type, optional expected `SourceFingerprint`; `SavedFamily` giữ family/asset IDs, decision revision và members; `OrganizationSession` giữ run ID, roots và families. `from_saved_run()` tạo root ID dạng `run_id:role`, family ID SHA-256 của run ID + NUL + asset ID, expected hash từ evidence snapshot.

`prepare_merge_split()` nhận các saved sessions, sort theo run ID để kết quả ổn định. Nó yêu cầu các sessions riêng biệt; MERGE cần ít nhất hai. Roots, asset IDs và family ownership được kiểm; source mismatch/unavailable là blocking issues, cancellation đi qua `FingerprintCancelled`. `MergePlan` chứa mode, run IDs, roots, members và `OrganizationIssue(code, detail, blocking)`; `blocked` là any blocking issue. Planned members mang run/root/asset/family/revision và đường dẫn nguồn/đích dự kiến để review biết lý do.

MERGE dùng folder “Gom chung”; SPLIT_SESSIONS dùng “Phiên-01”…; SPLIT_MEDIA dùng RAW/JPG/OTHER. XMP đi cùng loại ảnh có cùng stem/root, nếu không thì theo primary media. Casefold collision và file-versus-folder collision chặn plan; REPEATED_SOURCE_FILE/DUPLICATE_CONTENT chỉ là cảnh báo không blocking. Đây là **preview planner**, không có executor vật lý hoặc rollback riêng tự động đi kèm. Không nối thẳng planner này vào MOVE bằng suy luận tên chức năng. [multi_root.py](../src/otis_culling/sources/multi_root.py), [test_multi_root_organization.py](../tests/integration/test_multi_root_organization.py), [test_multi_root_organization_dialog.py](../tests/ui/test_multi_root_organization_dialog.py)

## 10. Learning và studio: lưu dữ liệu thật, phạm vi tác động có giới hạn

### 10.1. Ba khái niệm phải tách khi tái tạo

1. **Decision profile** là bộ thresholds/policy có tên, snapshot theo run. Chọn “cá nhân” hoặc “tiêu chuẩn” là cách chọn cấu hình; không tự chứng minh một model sở thích đã được học.
2. **Legacy local preferences** là tổng hợp review đã được phép học theo project. Module tuyên bố rõ các aggregates này không được dùng vào ranking tự động.
3. **Studio preferences v3** ghi nhận corrections/pairs, đánh giá một logistic model cục bộ và có thể hiển thị gợi ý cứu ảnh/thứ tự trong dialog studio. Threshold pitch được chấp nhận là đầu ra duy nhất trong nhánh này được đưa vào settings cho **lần phân tích mới**. Không có luồng tự chạy studio ranker bên trong `AnalysisEngine` để đổi toàn bộ KEEP/REJECT.

Luồng reachable là `MainWindow._commit_review()` → `SessionCatalog.update_decisions(manual_review=True,...)` → `PreferenceService` → `StudioPreferences.observe()`, nằm trong transaction review. Menu “Gu của studio…” nối `desktop/studio_preferences.py` với store/evaluation. `start_analysis()` gọi `studio.for_new_analysis(settings)` sau chọn profile đối với run mới; retry giữ settings snapshot đã chạy. Standard profile qua `ProfileController.configure_run()` đặt `learn_preferences=False`, dù dataclass base mặc định True. Bản viết lại không được dùng default của dataclass để tự nhận consent cho mọi phiên. [preferences.py](../src/otis_culling/learning/preferences.py), [studio.py](../src/otis_culling/learning/studio.py), [studio_preferences.py](../src/otis_culling/desktop/studio_preferences.py), [profile_editor.py](../src/otis_culling/desktop/profile_editor.py), [app.py](../src/otis_culling/app.py)

### 10.2. Consent, revision và vote legacy

`PreferenceProfile` frozen gồm `project_id`, `reviewed_count`, `kept`, `rejected`, `issue_counts: dict[str,dict[str,int]]`. `PreferenceService(connection)` dùng cùng connection catalog, tạo tables của studio và legacy. Chỉ ghi manual intent đã commit, settings `learn_preferences is True`, có applied review event của đúng run/asset và choice đúng với override hiện hành, record status OK. Không học từ auto_keep, việc mở lịch sử, reclassification hay model suggestion. Stale expected revision hoặc transaction rollback không được để sót contribution.

Với workflow v3 đang opt-in, observer chuyển vào studio và không đồng thời cộng legacy aggregate. Với workflow trước v3, vote được upsert theo run/asset nếu revision mới; asset key là SHA của JSON biểu diễn role, relative path, analysis digest. Aggregate theo project chọn latest sequence cho cùng asset key, tránh đếm lại ảnh đã copy/relink/rescan. Whitelist legacy chỉ gồm DUPLICATE, BLUR, BLUR_SUSPECTED_GLOBAL, EYES_CLOSED, HEAD_DOWN_EYE, DARK_IMAGE, UNREADABLE, RAW_UNSUPPORTED; unknown issue tags không được ghi.

| Table | Schema quan trọng |
|---|---|
| `local_preference_votes` | `sequence INTEGER PRIMARY KEY AUTOINCREMENT`; run ID TEXT NOT NULL FK session_catalog ON DELETE CASCADE; asset ID, asset key TEXT NOT NULL; revision INTEGER NOT NULL; nullable choice INTEGER CHECK 0/1; issues_json TEXT NOT NULL; UNIQUE(run_id, asset_id). |
| `local_preference_profiles` | `project_id TEXT PRIMARY KEY`; kept/rejected INTEGER NOT NULL; issues_json TEXT NOT NULL. |

Reset project xóa votes/profile tương ứng, không xóa lịch sử review hay thay quyết định ảnh. Forget run cascade votes và refresh aggregate. Migration từ catalog cũ không suy diễn consent từ những review đã có. Với v3 opt-out, `ignore_review()` còn ngăn một review bị từ chối học quay lại tập học về sau do thao tác undo/redo. [preferences.py](../src/otis_culling/learning/preferences.py), [test_local_preferences.py](../tests/integration/test_local_preferences.py)

### 10.3. Studio schema và identity

Studio dùng SHA-256 của **primary analysis fingerprint**, không dùng tên ảnh làm identity học. Digest phải 64 hex hợp lệ. Record eligible cần status OK, có digest, không diagnostic `METRICS_CACHE_STALE_REANALYZE`, không `merge_protected`. `flagged()` còn yêu cầu giao với các flags: BLUR, BLUR_SUSPECTED_GLOBAL, EYES_CLOSED, HEAD_DOWN_EYE, EYE_UNCERTAIN, DUPLICATE, DARK_IMAGE, TILT_WARNING, AWAY_FROM_CAMERA, FACE_REGION_UNCERTAIN, FACE_NOT_VISIBLE, POSSIBLE_OUTSIDER.

| Table | Cột, khóa và ownership |
|---|---|
| `studio_shoots` | project_id TEXT PRIMARY KEY; shoot TEXT NOT NULL. |
| `studio_members` | run_id TEXT NOT NULL FK catalog CASCADE; digest TEXT NOT NULL; PRIMARY KEY(run_id,digest). |
| `studio_genres` | run_id FK CASCADE, scene TEXT, genre TEXT đều NOT NULL; PRIMARY KEY(run_id,scene). |
| `studio_reviews` | seq INTEGER PRIMARY KEY; run_id FK CASCADE; asset_id/digest TEXT; choice/baseline INTEGER; features TEXT; version INTEGER, tất cả NOT NULL; UNIQUE(run_id,asset_id). |
| `studio_pairs` | seq INTEGER PRIMARY KEY; run_id FK CASCADE; scene, left_id, right_id, left_key, right_key TEXT; choice/baseline INTEGER; reason/features TEXT; version INTEGER, đều NOT NULL. |
| `studio_eye_corrections` | seq INTEGER PRIMARY KEY AUTOINCREMENT; run_id FK CASCADE; asset_id,digest,face_id TEXT; photo_revision INTEGER; pitch REAL; down INTEGER, đều NOT NULL. Index `studio_eye_face(run_id,asset_id,face_id,seq)`. |
| `studio_ignored_events` | event_id INTEGER PRIMARY KEY; run_id TEXT NOT NULL FK CASCADE. |
| `studio_reset_cursor` | singleton INTEGER PRIMARY KEY CHECK singleton=1; last_id INTEGER NOT NULL. |
| `studio_gates` | kind TEXT PRIMARY KEY; active INTEGER NOT NULL. |

Tên buổi chụp qua `" ".join(name.split()).casefold()`, dài 1…120 ký tự. Đặt tên buổi chụp enroll cả những ảnh chưa review trong project v3 đã opt-in. Trigger `studio_enrolled_member` trên insert snapshot bổ sung digest của ảnh đến sau nếu project đã có tên buổi chụp, workflow 3 và learn=1. Việc theo dõi cả ảnh chưa review cần cho chia folds: cùng bytes có mặt ở hai buổi không được lọt sang cả training lẫn validation như hai buổi độc lập.

Genres cố định: `formal` = “Ảnh nhóm nghi thức”, `portrait` = “Chân dung tạo dáng”, `reportage` = “Phóng sự”; mặc định formal. Đổi genre cần scene tồn tại trong saved run và learning đang bật. Scene ID lấy từ burst/scene evidence. Đây là metadata studio, không phải phép tự phân loại genre bằng model thị giác. [studio.py](../src/otis_culling/learning/studio.py)

### 10.4. Review, cặp so sánh và reset

`observe()` rút contribution cũ của run/asset trước khi cân nhắc contribution mới. Choice None, event nằm trước reset cursor, event đã ignored, record không flagged hoặc không eligible đều không được ghi vote mới. Vote lưu choice, baseline auto_keep, 10 numeric features và feature VERSION=1.

`choose_pair()` yêu cầu hai asset riêng, cùng scene của saved run, digest khác, status OK. Left/right được chuẩn hóa theo digest để cùng cặp không đổi dấu tùy thứ tự UI. Feature vector là hiệu hai ảnh; choice biểu thị bên trái thắng, baseline so theo `machine_order()`. Các reasons có preference, hands, smile, expression, donor. Donor được lưu để truy vết lựa chọn nhưng **loại khỏi training**; một donor vote mới có thể supersede preference cũ cùng cặp. `undo_pair()` xóa vote sequence mới nhất trong run/scene.

`machine_order()` dùng auto_keep trước, machine rank hoặc infinity, độ nét giảm dần, asset ID làm tie-break. Đây là baseline kỹ thuật; feedback so sánh có thể khác baseline nhưng không tự sửa decision.

Reset studio lưu high-water mark của `ui_review_history.id`, rồi xóa dữ liệu studio tương ứng, để undo/redo của review cũ không vô tình tạo lại training votes. Nó giữ nguyên authoritative review ledger và overrides. `ignore_review()` rút vote và ghi event ID opaque vào ignored events, giữ được ranh giới consent theo event thực tế.

Sửa nhãn eye/pitch dùng `correct_eye()` với cả `photo_revision` và `expected_event` là correction sequence cuối đã đọc. Photo revision hoặc event stale làm thao tác thất bại. Choice None undo một nhãn trước; muốn ghi nhãn cần workflow 3 opt-in, status OK, valid digest, sensitivity > 0, không stale marker, face ID duy nhất và measured pitch đạt điều kiện. Không thể dùng face index tùy tiện của một ảnh khác làm correction. [studio.py](../src/otis_culling/learning/studio.py), [test_v3_studio_preferences.py](../tests/integration/test_v3_studio_preferences.py), [test_v3_studio_preferences_dialog.py](../tests/ui/test_v3_studio_preferences_dialog.py)

### 10.5. Feature model và gate chất lượng

`studio_model.py` định nghĩa `VERSION=1`, `MIN_VOTES=300`, `MIN_PER_CLASS=60`, `MIN_SHOOTS=3`, `OPEN_GAIN=0.03`, `RETAIN_GAIN=0.01`. `Vote` frozen có keys tuple, shoot string, values tuple, choice bool, baseline bool. `Model` giữ NumPy fill/center/scale/weights và intercept; cung cấp logits/probability/explain. `Evaluation` giữ count, positive, shoots, gain optional, model optional; `active` tương đương có model.

Rescue features gồm mười giá trị:

| Nhóm | Features và nguồn |
|---|---|
| Flags / quota | Trùng, mắt nhắm, mờ; vị trí machine rank trừ 1 khi có duplicate set. |
| Mặt | Số mặt nhắm, tỷ lệ mặt nhắm, EAR, điểm nhắm mắt, độ nét mặt. Chỉ các faces VALID không BACKGROUND; medians cho measurements có nhiều mặt. |
| Toàn ảnh | Độ nét toàn khung qua log1p của giá trị không âm. |
| Pair bổ sung | Smile, pitch, yaw, khoảng cách thumb/index/palm, wrist/shoulder; cần measured observations hợp lệ. |

Giá trị chưa đo là None, không ép về “mặt tốt” hoặc “mắt mở”. Logistic fit chạy Newton tối đa 30 vòng, dừng nếu max step < 1e-6. Rescue median-impute từ training fold, center bằng mean và scale bằng RMS; scale < 1e-8 đổi thành 1. Pair model đặt fill/center bằng 0, intercept 0 để bảo toàn tính đối xứng: đảo hai ảnh đổi dấu utility. Regularization weights 0.03; rescue intercept dùng 1e-6. Probability clip logits trong ±40; explain chọn tối đa hai đóng góp rescue dương > 1e-6.

Validation không random-split ảnh. Code union các buổi chụp có chung file digest, kể cả ảnh chưa review; nhóm liên thông được giữ nguyên trong fold. Votes được dedupe latest theo keys. Cần ≥300 votes và ≥3 nhóm buổi độc lập; rescue còn cần ≥60 positive và ≥60 negative. Pair model không áp điều kiện 60 mỗi lớp. Chia tối đa năm folds theo nhóm; rescue training fold phải có cả hai classes. Nếu predicted logit gần 0 trong 1e-10, dùng baseline cho tie.

Gain là trung bình chênh lệch accuracy theo **buổi/nhóm** so với baseline, không cho một album cực lớn át mọi album nhỏ. Mở gate cần gain ≥0.03; gate đã active được giữ với gain ≥0.01, tolerance 1e-12. Hysteresis được lưu bằng `studio_gates`, còn model object được fit lại trong process khi evaluate; không có một background training daemon hay artifact model weights được export tự động.

Không diễn giải “300 votes” là 300 lần click bất kỳ, hay “3 buổi” là ba tên khác nhau nhưng cùng bộ ảnh. Các test threshold/hysteresis và duplicated shoots chính là specification cho những biên này. [studio_model.py](../src/otis_culling/learning/studio_model.py), [test_v3_studio_preferences.py](../tests/integration/test_v3_studio_preferences.py)

### 10.6. Gợi ý có thể hiện ra ở đâu?

`rescue()` chỉ xét ảnh flagged, auto_keep=False, chưa có override, eligible, settings opt-in và model active. Probability ≥0.5 được đưa vào danh sách gợi ý, sort score giảm dần rồi asset ID. Nó không set override hoặc đổi auto_keep.

`rank_scene()` bắt đầu bằng machine order; chỉ các slots của ảnh eligible chưa override được đổi thứ tự theo pair utility. Những ảnh không đủ điều kiện và ảnh đã người dùng quyết định giữ slot. Kết quả được dùng trong studio dialog khi xem scene, không ghi ngược quyết định của toàn session. Việc người dùng chấp nhận lựa chọn vẫn phải đi qua review transaction chuẩn (§8).

Test local opt-out còn patch socket và subprocess để bắt đường network/training ngoài ý muốn qua năm phiên học tắt; manual review/undo vẫn hoạt động. Phạm vi kết luận là nhánh local preferences/studio này. Tính năng review thị giác tùy chọn có cấu hình và adapter riêng được mô tả ở [04 — models](04_MODELS_VA_THUAT_TOAN.md); không dùng sự tồn tại của nhánh đó để nói studio đang gửi ảnh đi học. [desktop/studio_preferences.py](../src/otis_culling/desktop/studio_preferences.py), [test_local_preferences.py](../tests/integration/test_local_preferences.py)

### 10.7. Pitch calibration: đầu ra được áp dụng vào lần chạy mới

`pitch.py` có `DEFAULT_PITCH=15.0`, `MIN_CORRECTIONS=30`. `PitchFit` frozen giữ count, shoots, threshold optional, baseline_errors optional, heldout_errors optional.

`measured_pitch()` chỉ nhận pitch hữu hạn trong [-90,90], face VALID không BACKGROUND, width ≥40; eye gaze không DOWN, head direction không SIDE; có eye crop JPEG; cả hai visibility CLEAR; EAR mỗi mắt là số hữu hạn trong [0,1] và max EAR không vượt 2.3 × max(0.01,min EAR). Nếu có blur measurement hữu hạn <0.035 thì bỏ. Gate này nhằm không học nhãn từ evidence che khuất/mờ/tự mâu thuẫn.

Calibration lấy correction cuối theo (digest,face), gộp buổi có chung source digest, cần ít nhất 30 labels, hai nhóm buổi độc lập và cả hai classes. Candidate thresholds 5…40 độ, bước 0.5; minimize classification errors, tie ưu tiên gần 15 rồi threshold thấp hơn. Candidate phải giảm errors toàn tập so với 15. Tiếp đó grouped validation tối đa năm folds, mỗi training fold có cả hai classes; held-out tổng errors phải giảm nghiêm ngặt và mean lift theo nhóm phải >0. Không qua đủ gate thì threshold None.

`for_new_analysis()` chỉ set `studio_pitch_deg` từ report khi workflow ≥3 và learning bật; ngược lại None. Threshold được đóng băng trong run settings như các thresholds khác. Đổi labels/reset studio không viết lại các phiên đã lưu và không thay giữa một lần phân tích đang chạy. Test dùng 30 corrections trên ba buổi cho threshold 12, 29 labels không active, undo một label có thể tụt dưới ngưỡng; chia tên buổi nhưng toàn ảnh dùng chung một component cũng không qua gate. Đây là fixtures kiểm logic, không phải accuracy đo trên dữ liệu studio thực của người dùng. [pitch.py](../src/otis_culling/learning/pitch.py), [test_v3_studio_preferences.py](../tests/integration/test_v3_studio_preferences.py)

## 11. Concurrency, ownership và shutdown

### 11.1. Ai sở hữu tài nguyên nào?

| Tài nguyên | Owner / thời gian sống | Quy tắc cần bảo toàn |
|---|---|---|
| MainWindow, models Qt, catalog connection, review ledger dùng chung | GUI thread / app session | Chỉ commit UI-visible state sau DB transaction; không đem cùng SQLite connection dùng trực tiếp trong worker. |
| AnalysisWorker QThread | Một generation phân tích | Settings deep-copy; analyzer và checkpoint connection riêng; không phát terminal success trước cleanup/native worker exit. |
| Source enumerator thread | Trong analyze_stream | Queue hữu hạn, cooperative pause/cancel; finally stop + join, không bỏ daemon scan chạm folder sau khi run bị hủy. |
| Face inference process | Isolated analyzer / worker lifecycle | Spawn riêng, model manifests kiểm trong parent và child; frame đi shared memory, pipe mang metadata/kết quả. |
| Thumbnail/history/source verification/settings workers | Task/generation cụ thể | UI đối chiếu sender/generation/request identity trước áp dụng; stale completion không ghi đè view mới. |
| Copy/recovery worker | Transfer dialog và MainWindow shutdown registry | Không cho close dialog khi còn I/O; worker terminal signal sau finished. RequestInterruption không tự cắt copy loop. |
| Native model sessions, variant worker | Analyzer hoặc lazy worker đang dùng | Close trong finally; lỗi close ngăn success và trở thành failure diagnostic. |

Thứ tự đọc và ghi dữ liệu lớn không nằm toàn bộ trên GUI, nhưng không được hứa UI “không bao giờ có đọc đĩa”: một số xác minh choice/source family và preview gate vẫn có hash đồng bộ; xem UI spec cho chỗ chặn tương tác. [analysis.py](../src/otis_culling/analysis.py), [app.py](../src/otis_culling/app.py), [transfer_dialog.py](../src/otis_culling/desktop/transfer_dialog.py)

### 11.2. Cách ly model và giới hạn timeout

Isolated face analyzer có `startup_timeout_s=30.0` giây, `inference_timeout_s=15.0` giây, timeout clamp ít nhất 0.01. Frame phải NumPy uint8 H×W×3, dimensions dương và ≤64 MiB; sai raise `ValueError("INVALID_RGB_FRAME")`. Parent tạo shared_memory chứa frame, gửi lệnh analyze + tên shared memory + shape qua pipe; không serialize toàn frame lặp lại bằng Python pickle. Frame shared memory được close/unlink trong finally sau khi nhận kết quả; nếu lỗi/cancel thì child phải được stop/reap trước khi giải phóng frame. Sau một inference thành công, child vẫn sống để xử lý ảnh tiếp theo.

Receive poll mỗi 50 ms để kiểm cancellation, process alive và deadline. Quá hạn sinh `MODEL_WORKER_TIMEOUT`. Cancellation đi nhánh cooperative stop trước; lỗi khác có thể force stop. `_stop()` gửi close nếu process sống, đóng pipe **trước** join để worker đang blocked gửi reply được giải phóng; join 2 giây, còn sống thì terminate + join 1 giây, cuối cùng kill + join 1 giây. Các references process/connection bị clear. Đây là terminate process cách ly khi timeout, không phải gọi `QThread.terminate()` vào thread giữ DB hoặc đang copy.

Manifest digest và model identity phải xác minh cả ở parent lẫn child để việc worker spawn không tự mở file model khác. Thông số GPU của settings không biến đường này thành GPU backend: các adapter ONNX hiện dùng CPU provider, chi tiết ở doc04. [isolated_face.py](../src/otis_culling/models/isolated_face.py), [test_cooperative_model_shutdown.py](../tests/integration/test_cooperative_model_shutdown.py)

### 11.3. Đóng ứng dụng là quá trình drain có kiểm soát

MainWindow đặt `_close_pending`, ngừng timers/render/preview đang lên lịch và vô hiệu tương tác. Nó cancel tokens, requestInterruption mọi worker đang thuộc lifecycle, kể cả các QThreads source verification được tìm theo object name. Nếu còn worker chạy, close event bị ignore và timer kiểm lại khoảng 50 ms. Chỉ khi idle mới đóng ReviewHistory và SessionCatalog một lần; ReviewHistory dùng connection chung không tự đóng catalog connection trước owner.

Không publish success muộn vào cửa sổ đang đóng. Sender/generation guards vẫn áp dụng cả sau cancel hoặc sau chọn nguồn khác; queued Qt signals không tự biến mất khi requestInterruption. AnalysisWorker giữ terminal result tạm tới finished, rồi publish đúng một lần và giải phóng payload/assets_override. UI cancel ngay sau thread finish nhưng trước queued terminal dispatch vẫn phải bỏ result.

Không có bảo đảm deadline cứng cho mọi filesystem call: một OS read/hash bị treo hoặc native filesystem lock có thể kéo dài thời gian worker trở về checkpoint cancel. Source enumerator join và đang COPY có thể khiến shutdown phải chờ. Viết lại phải giữ cả sự trung thực này lẫn bất biến không đóng DB hoặc cửa sổ owner khi worker còn sử dụng tài nguyên. [app.py](../src/otis_culling/app.py), [test_shutdown.py](../tests/test_shutdown.py), [test_terminal_analysis_queue.py](../tests/ui/test_terminal_analysis_queue.py), [test_analysis_completion_lifecycle.py](../tests/ui/test_analysis_completion_lifecycle.py), [test_transfer_close_lifecycle.py](../tests/ui/test_transfer_close_lifecycle.py)

## 12. Ma trận lỗi và hợp đồng nghiệm thu khi viết lại

### 12.1. Không gộp mọi thất bại thành “ảnh lỗi”

| Tình huống | Điều code cần giữ | Không được suy diễn |
|---|---|---|
| Root mất, reparse hoặc scope sai | Diagnostic/source preview failure; không publish nguồn mới như đã hợp lệ. | Không âm thầm đổi root sang parent hoặc theo link. |
| Một ảnh không decode / RAW backend thiếu | Record technical, diagnostic cụ thể; worker vẫn có thể xử lý neighbors. | Không biến lỗi kỹ thuật thành quyết định chất lượng REJECT hợp lệ để transfer. |
| Model unavailable/timeout | Evidence/status diagnostic; retry cache phải cho phép đo lại record lỗi. | Không giữ cache “đã phân tích” vĩnh viễn chỉ vì file không đổi. |
| Source đổi sau lần đo | Fingerprint mismatch, bỏ stale evidence hoặc đo lại; chặn transfer. | Không refresh hash snapshot sang bytes mới rồi giữ verdict cũ. |
| Source dimension/orientation chưa biết | Gắn cờ nguồn dimensions unknown; dùng chuẩn upright nhất quán cho box/crop. | Không lấy kích thước preview RAW làm full-resolution camera size đã xác nhận. |
| Cancel/generation mới | Bỏ stale queued events, giữ checkpoint hợp lệ, đợi worker idle. | Không nhận complete của run cũ vào run mới dù asset ID trùng. |
| Catalog save lỗi | Không active run ID, không 100% thành công, transfer disabled. | Không cho chuyển file dựa trên kết quả chỉ còn trên RAM. |
| Review/settings stale revision | Rollback cùng ledger/snapshots/counts/learning; giữ UI state cũ hoặc báo conflict. | Không ghi override trước rồi sửa revision sau. |
| Legacy JSON mirror lỗi | SQL commit vẫn authoritative; cảnh báo mirror riêng. | Không rollback quyết định đã commit hoặc báo người dùng mất review. |
| Copy destination collision | Preflight/commit abort hoặc conflict, giữ nguồn và file đích hiện hữu. | Không tự SKIP/RENAME_NEW theo enum chưa được executor dùng. |
| Crash sau file publish | Journal ownership quyết định resume; publication thiếu evidence => conflict. | Không coi equal bytes đủ quyền xóa/nhận ownership. |
| Index hỏng, JSONL tốt | Quarantine index, rebuild từ log; terminal log thắng index. | Không forward-recover một giao dịch đã commit. |
| Original thiếu không có removal intent | Manual conflict; không xóa thêm, không bịa provenance. | Không dùng file count để suy ra đã từng MOVE. |
| Opt-out/reset learning | Không contribution mới; manual review tiếp tục hoạt động. | Không học lại từ toàn ledger lịch sử khi bật lại. |

### 12.2. Test map theo ranh giới, không chỉ theo tên module

| Bất biến cần nghiệm thu | Tests đã có trong SOURCE |
|---|---|
| Streaming cho kết quả trước khi enumerate xong; companion arrival không infer lại neighbors; chỉ source đổi bị đo lại | [test_v3_stream_analysis.py](../tests/integration/test_v3_stream_analysis.py), [test_stream_checkpoint_writes.py](../tests/integration/test_stream_checkpoint_writes.py) |
| Cache retry đúng lỗi transient; fingerprint analysis không bị refresh bởi catalog | [test_analysis_checkpoint_retry.py](../tests/integration/test_analysis_checkpoint_retry.py), [test_analysis_source_fingerprints.py](../tests/integration/test_analysis_source_fingerprints.py) |
| Generation, strict progress và cancellation | [test_run_generation_and_cancel.py](../tests/integration/test_run_generation_and_cancel.py), [test_run_state_strict.py](../tests/integration/test_run_state_strict.py), [test_terminal_analysis_queue.py](../tests/ui/test_terminal_analysis_queue.py) |
| Terminal success sau cleanup; native child cooperative shutdown | [test_analysis_completion_lifecycle.py](../tests/ui/test_analysis_completion_lifecycle.py), [test_cooperative_model_shutdown.py](../tests/integration/test_cooperative_model_shutdown.py) |
| EXIF, root identity, RAW/JPG pairing, unreadable metadata | [test_source_roots_and_exif.py](../tests/integration/test_source_roots_and_exif.py), [test_camera_metadata_scan.py](../tests/integration/test_camera_metadata_scan.py) |
| Review transaction, undo/redo, settings rollback, session save gate | [test_transactional_review_settings.py](../tests/ui/test_transactional_review_settings.py), [test_session_lifecycle_atomicity.py](../tests/ui/test_session_lifecycle_atomicity.py), [test_json_mirror_failure_safe.py](../tests/integration/test_json_mirror_failure_safe.py) |
| Relink, review ledger migration, stale settings/dialog | [test_session_snapshot_relink.py](../tests/integration/test_session_snapshot_relink.py), [test_review_ledger_migration.py](../tests/integration/test_review_ledger_migration.py), [test_settings_concurrent_relink.py](../tests/ui/test_settings_concurrent_relink.py) |
| COPY family / source fingerprint / ownership / partial publication | [test_transfer_plan_preflight.py](../tests/unit/test_transfer_plan_preflight.py), [test_verified_copy_atomic.py](../tests/integration/test_verified_copy_atomic.py), [test_dual_root_copy_family.py](../tests/integration/test_dual_root_copy_family.py), [test_copy_fault_checkpoints.py](../tests/integration/test_copy_fault_checkpoints.py) |
| Durable journal, corrupt index, restart, torn-tail restrictions | [test_transfer_review_recovery.py](../tests/integration/test_transfer_review_recovery.py), [test_transfer_independent_findings.py](../tests/integration/test_transfer_independent_findings.py), [test_transfer_safety_boundaries.py](../tests/integration/test_transfer_safety_boundaries.py) |
| MOVE opt-in gate, verified vault, rollback ownership | [test_move_recovery_fault_matrix.py](../tests/integration/test_move_recovery_fault_matrix.py), [test_transfer_confirm_and_noop.py](../tests/ui/test_transfer_confirm_and_noop.py) |
| Planner nhiều phiên giữ family và phát hiện collision | [test_multi_root_organization.py](../tests/integration/test_multi_root_organization.py) |
| Không suy diễn consent; local learning opt-out; duplicate shoots; threshold/hysteresis/pitch | [test_local_preferences.py](../tests/integration/test_local_preferences.py), [test_v3_studio_preferences.py](../tests/integration/test_v3_studio_preferences.py), [test_v3_studio_preferences_dialog.py](../tests/ui/test_v3_studio_preferences_dialog.py) |

Các test là executable specification của những hành vi đã được code hóa; một test tồn tại không tự chứng minh nó vừa chạy trên máy đang dùng. Kết quả chạy, dependencies, skip conditions và cách tái tạo độc lập thuộc [05](05_BUILD_KIEM_THU_VA_TAI_TAO.md). Công thức vision, policy thresholds và quyết định nhóm thuộc [04](04_MODELS_VA_THUAT_TOAN.md); labels, shortcuts, bố cục và interactions thuộc [02](02_GIAO_DIEN_VA_TUONG_TAC.md). Một implementation tương đương cần cùng lúc giữ state/data contracts ở tài liệu này và các quyết định quan sát được trong hai tài liệu đó.

### 12.3. Những giới hạn hiện hữu cần giữ minh bạch

Bản hiện tại còn tồn tại hai lớp DTO/repository và các modules hợp đồng chưa nối đầy đủ vào desktop. Khi refactor có thể hợp nhất, nhưng trước khi thay phải có migration và mapping rõ ID/revision/override/state. Không “dọn” legacy tables hoặc checkpoint contexts bằng suy luận tên cũ; phải bảo toàn dữ liệu người dùng và consent.

Migrations hiện dựa trên schema hiện có cùng markers; desktop catalog không phải một chuỗi migration numbered giống domain repository. Bản phát hành đầu tiên bắt đầu với thư mục dữ liệu trống; mã vẫn giữ các bước nhập dữ liệu workflow 2 vào catalog workflow 3 nằm trong cùng thư mục, nhưng không đọc dữ liệu của các bản thử nghiệm trước khi đổi tên.

Các bằng chứng crop/pixel/model evidence đã có trong SQLite/JSON snapshot là dữ liệu ảnh dẫn xuất. Khi thiết kế export, backup hoặc support bundle cần xét đúng dữ liệu này; không mô tả payload là “chỉ vài con số” hoặc “không chứa pixel”. Việc không lưu nguyên JPEG nguồn không đồng nghĩa không chứa nội dung thị giác.

Nếu mục tiêu là tái tạo bản hiện tại, trạng thái chuẩn là: UI chỉ COPY; manual intent thắng trong các ranh giới policy được định nghĩa; mọi transfer dựa trên snapshot đã lưu và source evidence hiện hành; cancellation không hồi sinh run cũ; learning opt-in và không tự sửa quyết định. Bất kỳ thay đổi một trong các ranh giới đó cần ghi như thay đổi sản phẩm có chủ ý, với tests bảo vệ mới, thay vì được giấu trong một lần viết lại kiến trúc.


## Bổ sung 24/12/2026 · Pipeline nhánh V3

- Phiên pool liên tục gộp lượt đo đang chờ theo ID, path và xung đột ghép. Probe theo chỗ trống cửa sổ 24, kể cả RAW còn lại sau ghép. Commit theo thứ tự, gom lượt finalize sau khi nhận kết quả. Tính nhãn khi có cảnh có thể đóng. Mẫu nhóm tạm trong pool sau 16 ảnh đầu cập nhật mỗi 64 ảnh. Chốt cuối vẫn chạy đủ.
- Khi chốt nguồn, coordinator xác minh lần lượt tại lúc dùng từng family. Không dùng bảng hash toàn album đã tính trước. Hash của lượt xác minh lại có purpose final. Probe không cấp quyền tái sử dụng bằng chứng.
- Giới hạn decode và ngân sách byte RGB là hai cơ chế riêng. Dự trù 3 × chiều rộng × chiều cao tới close hoặc lỗi. Mức thử là 10% RAM khả dụng lúc tạo pool. Một frame lớn hơn có thể chạy một mình sau kiểm tra kích thước. Đây là ước lượng RGB, không bao gồm mọi cấp phát native. Planner RSS vẫn áp dụng.
- Đối với mục tiêu ADAPTIVE đã quan sát, so trung vị ba cửa sổ liên tiếp được lấy mẫu khi còn việc, mỗi cửa sổ tối thiểu 24 kết quả thành công. Chọn mức thấp nhất đạt 95% tốc độ tốt nhất trong các mức đủ mẫu. Không tăng vượt planner, không tự mở thêm lượt chấm. Nếu không có hai mức so được, giữ planner. Mẫu throughput chỉ nằm trong phiên.
- Factory v9 lưu bảng riêng. Trên CSDL có bảng v1–8, giữ đường đọc cũ đến khi chuyển. Không sửa snapshot lịch sử. Phiên bản tiền xử lý tay preview-only-v1 tách khóa raw observation và checkpoint, lưu hand_state theo người.
