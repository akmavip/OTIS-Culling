# 04 · Mô hình, phép đo và thuật toán quyết định của OTIS_CULLING

**Phạm vi:** OTIS_CULLING, bản phát hành đầu tiên (số hiệu nội bộ `1.0.0`, không hiển thị). Đặc tả này mô tả mã thực thi trong thư mục `src`, đã đối chiếu bằng đọc mã và các ca thử có sẵn. Tài liệu không phải báo cáo đo lại chất lượng model. Các đường dẫn tương đối tính từ thư mục `SPEC`.

## 1. Cách đọc và ranh giới tương đương

Bản hiện tại gồm ba tầng riêng: **phép đo** trên pixel; **quan hệ giữa ảnh/chủ thể**; **chính sách giao ảnh**. `CLOSED`, `BLUR`, `REVIEW` của cặp ảnh và `reject` của ảnh không đồng nghĩa. Một ảnh có nhãn bất định có thể vẫn được giữ theo fallback; một ảnh hoàn toàn tốt có thể bị bỏ vì một ảnh đại diện đã được chọn. `Bỏ` ở đây là trạng thái duyệt, không phải lệnh xóa tệp.

Nguồn chuẩn là các hàm được dẫn bên dưới. Lưu ý: cờ “automatic rejection disabled” của provider khuôn mặt (`automatic_rejection_allowed=false` trong PROVENANCE) chỉ nói về riêng provider đó; chính sách có tên của bản hiện tại vẫn có thể loại ảnh khi có thêm bằng chứng đối chiếu độc lập. [Nguồn: core.py](../src/otis_culling/core.py), [decision_policy.py](../src/otis_culling/culling/decision_policy.py).

### 1.1 Hợp đồng dữ liệu tối thiểu

| Thành phần | Nội dung cần giữ nguyên khi dựng lại |
|---|---|
| `PhotoAsset` | `asset_id`, nguồn chính, root, đường dẫn tương đối, companions JPG/RAW/XMP, kích thước nguồn đứng đúng chiều và cờ `source_dimensions_known`, thời gian và `timestamp_confidence`, `pair_conflict`. Không dùng kích thước tensor thay cho kích thước nguồn. |
| `PhotoAnalysis` | `status`, `eye_status`, `face_count`, `face_regions`, `sharpness`, pHash 32 byte, chữ ký màu 6 số, thumbnail PNG, `source_fingerprints`, `face_evidence`, `quality_evidence`, `diagnostics`, `workflow_version`. |
| `PhotoDecision` | Tập `issues`; `auto_keep`; override `None/True/False`; `reason_codes`; `machine_rank`; `group_id`; `revision`. `is_kept` chỉ xét auto/override nên không thay thế được hàm kết quả cuối của workflow 3. |
| Hình học | Hộp `[x,y,w,h]` chuẩn hóa theo ảnh RGB đã EXIF-upright, tọa độ từ góc trên trái. Trái/phải của v3 là giải phẫu của người trong ảnh. Đổi crop sang ảnh nguồn phải biến đổi cả gốc lẫn kích thước. |
| Trạng thái cuối | `keep`, `reject`, `review`, `technical`, `source`; ánh xạ giao ảnh `True`, `False`, hoặc `None`. Dùng `disposition`/`record_outcome`, không suy ra từ màu nhãn hay `auto_keep` đơn lẻ. |
| Bằng chứng gắn nguồn | SHA-256 của từng tệp trong family; model SHA, preprocess version; snapshot cấu hình và profile. Thay nguồn/model không được âm thầm tái sử dụng nhãn cũ. |

`face_evidence` có pixel thu nhỏ: `face_signature` là 6×6×3 số; `region_signatures` là 4×3×3 số; `eye_crop_jpeg` là JPEG quality 80, tối đa 156×64, mã hóa Base64. `quality_evidence.variant_observation.frame` là Base64 32×32×4 byte RGB cộng texture Laplacian. Vì vậy bằng chứng không chỉ có metadata. [Nguồn: engine.PhotoAnalysis](../src/otis_culling/engine.py), [subject_measurements.measure_face](../src/otis_culling/models/subject_measurements.py), [variant_landmarks._summary](../src/otis_culling/models/variant_landmarks.py).

### 1.2 Thứ tự pipeline cần tái hiện

1. Quét, ghép family, giữ vấn đề nguồn riêng; chụp fingerprint trước khi đọc pixel.
2. Decode nguồn chính thành RGB uint8 đứng đúng chiều, cạnh dài tối đa 1600; tạo pHash, sharpness toàn khung, chữ ký màu và thumbnail PNG 450.
3. Đo exposure, global blur và đường cấu trúc nghiêng; lưu số đo trước khi áp ngưỡng.
4. Face Landmarker → EAR, blendshape, góc đầu, ROI, độ nét mặt; BlinkCNN trên hai mắt; Selfie Multiclass trên crop mặt; YuNet chỉ là fallback định vị.
5. Với v3, đọc nguồn chi tiết để đo lại tối đa sáu mặt khó; sau đó đo pose và tay. Chụp lại fingerprint ảnh chính để phát hiện nguồn đổi trong lúc đo.
6. Gom ứng viên thành cảnh bằng thời gian/pHash/màu/DINO; theo dõi cùng người, chọn chủ thể, tái phân loại mắt, che khuất và người tách cụm; bảo vệ nguồn ghép bổ trợ.
7. Trong cảnh, so mọi cặp cần thiết theo family nguồn, raster, thân/tay/mặt và pixel nguồn; phân biệt CONFIRMED, MOMENT, VARIANT, REVIEW. Chỉ bộ qua complete-link mới được thu gọn.
8. Đánh giá profile, chọn thành viên đủ điều kiện làm đại diện, xếp hạng; áp chính sách một đại diện sạch của bản hiện tại; tính kết quả cuối theo override và bảo vệ.
9. Lưu bằng chứng/snapshot/revision. Qwen chỉ nhận những ca được chọn trong luồng duyệt AI riêng; không nằm trên đường bắt buộc của mỗi ảnh.

`analyze_asset` thực hiện 1–5; `finalize_groups` tạo verifier rồi `DuplicateService.apply_groups`; v3 chuyển sang `apply_scenes`, `analyze_scene_subjects`, `protect_complementary_sources`, `refresh_scene_variants`, `resolve_set` và `evaluate`. Bản cập nhật nhóm trực tiếp là **PROVISIONAL**, không phải xác nhận bộ trùng cuối. [Nguồn: engine.py](../src/otis_culling/engine.py), [scenes.py](../src/otis_culling/culling/scenes.py).

## 2. Mặc định và cấu hình có hiệu lực

**Lần chạy native khi chưa bật gu cá nhân:** `ProfileController.configure_run` chọn `factory_snapshot("automatic")`, đổi tên thành “Lọc tiêu chuẩn”, đặt `learn_preferences=False` và `studio_pitch_deg=None`, rồi chụp snapshot vào lần phân tích. Khi đã bật gu cá nhân, profile/mode người dùng chọn mới có hiệu lực. Bảng dưới ghi mặc định dataclass/factory; `factory_snapshot()` mặc định less_review và lựa chọn profile đã lưu không quyết định mode của lần chạy khi công tắc gu đang tắt. [Nguồn: profile_editor.ProfileController.configure_run](../src/otis_culling/desktop/profile_editor.py), [app.MainWindow.start_analysis](../src/otis_culling/app.py).

| Giá trị | Mặc định/miền |
|---|---|
| `blur_sensitivity`, `eye_sensitivity` | 67; số nguyên 0–100; 0 tắt phân loại tương ứng |
| `duplicate_sensitivity` | 50; 0–100; 0 dừng gom ứng viên trùng |
| `minimum_eye_openness` | 0,13; 0,04–0,35 |
| `studio_pitch_deg` | `None`; nếu có 5–40 độ, chỉ dùng khi `learn_preferences=True` |
| Nghiêng | `tilt_enabled=False`; `intentional_tilt_deg=10`, 0–90 độ; so sánh nghiêm ngặt `abs(angle)>threshold` |
| Tối | `dark_warning_enabled=False`; profile `dark_pixel_level=30`, `dark_fraction=0.85` |
| Gom người | Profile `cluster_min=2`, `cluster_gap=2.5`; miền 2–12 và 0,5–10 |
| Ý đồ / phạm vi | Profile `scene_intent=natural`, `subject_scope=primary`; `representative=quality` |
| Khoảnh khắc | Profile `moment_style=balanced`; lựa chọn off/strict/balanced/compact |
| Profile factory | id `otis`, tên “OTIS mặc định”, version 1, mode mặc định `less_review` |
| Quota cũ | PERCENT 30%, COUNT dự phòng 3; miền count 1–10; percent 10–100 bước 10 |
| Học gu / GPU / worker | Domain mặc định `learn_preferences=True`, `use_gpu=False`, `worker_count=0` (0–128). Hai trường cuối không được các adapter hiện tại sử dụng để chọn GPU/số luồng. |
| Phiên bản workflow | Cả hai dataclass settings có mặc định 2; app v3 phải truyền workflow 3 và snapshot profile. Không chỉ tạo settings mặc định rồi giả định có hành vi hiện tại v3. |

Profile lưu bản sao đầy đủ cho mỗi lượt. `snapshot_settings` ánh xạ tham số trùng tên thuộc tính settings rồi deepcopy policy; field không thuộc settings tiếp tục nằm trong `decision_policy.params`. Có hai lớp `CullingSettings`: lõi `core.py` và schema được kiểm tra ở `domain/settings.py`; dựng lại phải chủ động chuyển đổi theo luồng app. `down_pose_deg=12` ở schema không phải ngưỡng head-direction v3; v3 đo `DOWN` tại pitch ≥15 hoặc ngưỡng studio đã học. [Nguồn: otis_profiles.PARAMS/factory_snapshot/snapshot_settings](../src/otis_culling/otis_profiles.py), [domain/settings.py](../src/otis_culling/domain/settings.py), [core.py](../src/otis_culling/core.py).

## 3. Danh mục mô hình và danh tính byte

### 3.1 Trọng số của đường phân tích ảnh

Các đường dẫn sau là vị trí trong repository. Face Landmarker được nhúng vào EXE khi build; tám tệp còn lại nằm trong thư mục `models` ở gốc repository, chính là thư mục `models` nằm cạnh `OTIS_CULLING.exe`. SHA bên dưới là định danh được mã pin; test `test_repository_models_match_the_pinned_hashes` kiểm tra tệp trong repository đúng từng byte. SHA không tự chứng minh chất lượng model.

| Tài sản / đường dẫn | Byte | SHA-256 đầy đủ | Vai trò |
|---|---:|---|---|
| [face_landmarker.task](../assets/models/face_landmarker.task) | 3.758.596 | `64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff` | MediaPipe Face Landmarker float16/v1; nhúng trong EXE |
| [pose_landmarker_lite.task](../models/pose_landmarker_lite.task) | 5.777.746 | `59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a` | Thân, vai, cổ tay |
| [hand_landmarker.task](../models/hand_landmarker.task) | 7.819.105 | `fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1` | 21 điểm tay trên crop cổ tay |
| [selfie_multiclass.onnx](../models/selfie_multiclass.onnx) | 16.454.560 | `35ec1ecd9ee7f85073c99c00020b7f6751b69506eeacf683bc8665f6117f85b0` | Sáu lớp vùng tóc/da/quần áo/nền/phụ kiện |
| [dinov2_small_uint8.onnx](../models/dinov2_small_uint8.onnx) | 24.446.700 | `c179f8f7f592449c4c1bca4cd124a7538021428c5ffb89afde9503935b197efb` | DINO bốn vùng, ứng viên gom cảnh |
| [clip_vision_uint8.onnx](../models/clip_vision_uint8.onnx) | 88.648.915 | `b95448754a6ae56964ec80c570c80bb9863787ee85f51b664abed8c0e5f22a7a` | Kiểm thêm tương đồng hình ảnh khi mode dino-clip |
| [face_detection_yunet_2023mar.onnx](../models/face_detection_yunet_2023mar.onnx) | 232.589 | `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4` | Định vị mặt khi landmark không tìm được mặt |
| [blinkcnn.onnx](../models/blinkcnn.onnx) | 20.073.974 | `6ae7083ad1883c5ab512d559764a9db14a45df441f189a32fd5269bf538a56b4` | Điểm đóng mắt thô có dấu cho từng mắt |
| [pca_dinov2_32.npz](../models/pca_dinov2_32.npz) | 51.180 | `67caf012c1d14240116be14339bfb32e49518e4e8c97f2fbd7c75905ab627414` | `mu(384)`, `w(32,384)`, chiếu DINO từng vùng |

Nguồn pin: [pilot_assets.REFERENCE_FILES](../src/otis_culling/models/pilot_assets.py), [variant_landmarks.MODELS](../src/otis_culling/models/variant_landmarks.py), [face_parsing.MODEL_SHA256](../src/otis_culling/models/face_parsing.py), [PROVENANCE.json](../assets/models/PROVENANCE.json). Tên “uint8” mô tả trọng số được đặt tên như vậy; input của adapter ONNX DINO/CLIP vẫn là float32 chuẩn hóa, không phải tensor uint8.

### 3.2 Xuất xứ, giấy phép và giới hạn xác nhận

* Face Landmarker có manifest `model_id=mediapipe-face-landmarker-float16-v1`, preprocess `mediapipe-rgb-upright-v1`; hồ sơ đi kèm ghi Apache-2.0, link tải Google `face_landmarker/face_landmarker/float16/1/face_landmarker.task`, ba model card và repository được docs Google liên kết. License text SHA `cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30`. Hồ sơ đồng thời ghi `quality_approval=false`, `automatic_rejection_allowed=false`. Đây là nội dung provenance đã lưu, không phải một lần xác minh pháp lý mới.
* Selfie là bản ONNX do `senty-au/selfie_multiclass_256x256-ONNX` công bố từ Google MediaPipe Selfie Multiclass 256×256. Tài liệu nguồn ghi Google và bản chuyển đổi đều Apache-2.0; hash model gốc được ghi `c6748b1253a99067ef71f7e26ca71096cd449baefa8f101900ea23016507e0e0`.
* Pose và Hand được mã pin hash và tên task (họ model MediaPipe). Chưa có manifest giấy phép riêng theo từng tệp như bundle face; nên bổ sung hồ sơ nguồn/phiên bản/giấy phép của đúng byte. Không thay hash trong mã để hợp thức hóa một asset khác.
* Năm asset tham chiếu (Blink, DINO, CLIP, YuNet, PCA) thuộc ứng dụng tiền thân của chủ dự án; chủ dự án giữ quyền với chúng và đã đưa chúng vào repository. Trong mã chúng vẫn mang tên kỹ thuật “pilot” (`pilot_assets.py`). `REFERENCE_FILES` là allowlist danh tính theo SHA-256. Một model cùng họ tải ở nơi khác không phải tài sản tương đương về preprocessing và output.
* `private_research.py` là đường lịch sử: opt-in nội dung `LOCAL_EVALUATION_ONLY`, tên `PRIVATE_RESEARCH_OPT_IN.txt`, đúng hash Google; luôn `auto_reject_allowed=False`, `redistribution_allowed=False`. Comment “license chưa xác minh” của module lịch sử không được dùng thay provenance mới của bundle face. [Mã xác thực](../src/otis_culling/models/manifest.py), [private_research.py](../src/otis_culling/models/private_research.py).

### 3.3 Phát hiện đường dẫn và quyền nạp thực tế

`model_directory()`: ưu tiên biến `OTIS_CULLING_MODELS` (chỉ dùng cho phát triển/kiểm thử); bản đóng gói dùng `<thư mục chứa EXE>/models`; chạy từ source dùng `<gốc repository>/models`. Vị trí luôn suy ra từ nơi chương trình đang chạy, không đọc đường dẫn tuyệt đối nào được ghi sẵn, nên có thể clone, copy hoặc di chuyển cả thư mục sang máy khác. Đây là nơi tìm cả tám model ngoài EXE (Pose, Hand, Selfie và năm asset tham chiếu), không phải cơ chế tìm bundled face. Test: [test_installed_models.py](../tests/unit/test_installed_models.py).

`pilot_path(kind)` luôn trả `model_directory()/<tên tệp>` với tên tệp phẳng trong `REFERENCE_FILES` (không còn thư mục con). `group_mode()`: biến `OTIS_CULLING_GROUP_MODE` thắng; nếu không, mặc định `dino` khi tệp DINO có mặt trong thư mục models, ngược lại `off`. Quy tắc này giống nhau khi chạy EXE và chạy source, nên hai cách chạy cho cùng kết quả mà không cần đặt biến môi trường. Các mode hoạt động là `dino`, `dino-clip`; giá trị khác khiến verifier không được tạo. Path có tồn tại trong resolver chưa có nghĩa hash hoặc runtime nạp thành công.

`default_model_paths()`: face từ `OTIS_CULLING_FACE_LANDMARKER`; blink từ `OTIS_CULLING_BLINKCNN`, nếu không có thì pilot Blink đúng hash. Face không được chỉ rõ sẽ xét `%LOCALAPPDATA%/OTIS_CULLING/models/face_landmarker.task` với manifest hợp lệ (hoặc opt-in nghiên cứu có `OTIS_CULLING_ENABLE_FACE_RESEARCH=1`), sau đó `bundled_face_model()` tại `_MEIPASS/assets/models` hoặc `assets/models`. Bundle chỉ được nhận nếu license text tồn tại, manifest hợp lệ và hash đúng pin chính thức. `IsolatedFaceAnalyzer` vẫn xác thực manifest trong cả parent và child trước suy luận; đường nghiên cứu không phải bypass của worker chuẩn.

Manifest gồm đúng bốn field `model_id`, `sha256`, `license`, `preprocess_version`. License allowlist: MIT, Apache-2.0, BSD-3-Clause, CC0-1.0, USER_LICENSED; giá trị USER_LICENSED còn cần file `LICENSE_EVIDENCE.txt`. Với embedding tùy chỉnh, `model_id` phải là dino/clip và preprocess phải đúng `otis-rgb224-box-spatial2x2-v1`. DINO PCA chỉ nhận đúng pin pilot. [Nguồn: installed.py](../src/otis_culling/models/installed.py), [face.default_model_paths](../src/otis_culling/face.py), [bundled.py](../src/otis_culling/models/bundled.py), [isolated_face.py](../src/otis_culling/models/isolated_face.py), [embeddings.py](../src/otis_culling/models/embeddings.py).

### 3.4 Runtime của bản Windows

Build lock ghi Windows AMD64, CPython 3.12.10, MediaPipe 0.10.35, ONNX Runtime 1.24.4, OpenCV-contrib-python 5.1.0.95, NumPy 2.2.6, Pillow 12.3.0, rawpy 0.28.0, PySide6 6.9.3, PyInstaller 6.22.3. Chỉ cài wheel OpenCV-contrib theo lock để tránh hai wheel cùng ghi module cv2. Spec one-file nhúng năm file của bundle face (task, manifest, license, NOTICE, PROVENANCE), thu native data/binaries/modules của rawpy và mediapipe, cùng dynamic libraries onnxruntime. Pose/Hand/Selfie và năm asset tham chiếu là tài sản ngoài EXE trong thư mục `models`; không mặc định đã được nhúng chỉ vì dependency runtime có mặt. [Lock Windows](../requirements-windows-build.txt), [PyInstaller spec](../OTIS_CULLING.spec).

## 4. Decode và phép đo hình ảnh

### 4.1 JPG, RAW và giữ hướng ảnh

`load_rgb(path,max_side=1600)` trả contiguous NumPy `uint8 H×W×3 RGB`. Ảnh thường được PIL mở và `ImageOps.exif_transpose(in_place=True)` trước đổi mode/resize; thumbnail Lanczos giữ tỷ lệ. RAW ưu tiên `rawpy.extract_thumb()`: embedded JPEG được EXIF-transpose; bitmap đổi RGB. Không có thumbnail thì `postprocess(use_camera_wb=True,no_auto_bright=True,output_bps=8,output_color=sRGB)`. Không áp tự làm sáng trước đo tối. Các đuôi RAW được nhận: CR2, CR3, NEF, ARW, DNG, RAF; đây là danh sách bộ quét, không đảm bảo mọi máy ảnh tương ứng decode được.

Thiếu rawpy phát `RAW_DECODER_NOT_INSTALLED`; lỗi preview phát `RAW_PREVIEW_UNAVAILABLE:<class>` qua `UnsupportedRawPreview`, rồi record `status=UNSUPPORTED`, issue `RAW_UNSUPPORTED`, eye UNKNOWN. Lỗi đọc khác tạo `UNREADABLE`, issue UNREADABLE, diagnostic `IMAGE_READ_FAILED:<class>:<message>`; với v3 record được tạo lại để không để sót nửa bằng chứng. Profile đưa nguồn chưa đọc được vào technical, kể cả khi một biến auto_keep cũ là False. API riêng `RawDecoder.decode_preview(max_side=512)` có Diagnostic `RAW_UNSUPPORTED/RAW_DECODE_FAILED`; không nhầm nó với đường engine 1600. [Nguồn: analysis.load_rgb/_decode_raw_preview](../src/otis_culling/analysis.py), [sources/raw_decoder.py](../src/otis_culling/sources/raw_decoder.py), [engine.analyze_asset](../src/otis_culling/engine.py).

Nguồn thường được đọc header lại trong worker để lấy kích thước EXIF-upright gốc. RAW chưa có kích thước nguồn chắc chắn dùng kích thước preview và `source_dimensions_known=False`. Fingerprint sau đo phải khớp trước đo, nếu không có `SOURCE_CHANGED_DURING_ANALYSIS`. Ở v3 thời gian từ EXIF hoặc mtime fingerprint được cập nhật; chỉ EXIF và PROVIDED được xem là thời gian tin cậy khi ghép thời gian.

### 4.2 Sharpness, blur mặt và blur toàn khung

`grayscale_900`: OpenCV RGB→GRAY, nếu cạnh dài >900 thì INTER_AREA về 900, kích thước round. Sharpness toàn khung là phương sai `Laplacian(gray,CV_64F)`. Đây là giá trị không chuẩn hóa, chỉ dùng trong cùng nhóm metric FRAME.

Với crop bounding box landmark mặt rộng w pixel, đặt L = Var(Laplacian(gray)), s = Std(gray). Công thức:

```text
B = L / max(s*s, 1e-9) * (w/100)^1.5
```

Nếu thiếu L/s hoặc w<55, B=None. Hàm sử dụng crop mặt rồi grayscale_900; không có mạng neural riêng để đo blur mặt. Ngưỡng `blur_threshold(sensitivity)` là None khi sensitivity≤0; cố định 0,045 khi 1–33; nội suy tuyến tính qua (33;0,045), (67;0,0516), (100;0,059). **B < ngưỡng** mới là mờ, bằng ngưỡng không mờ. Tầng `classify_face_blur` bỏ số đo None/nonfinite; không còn số hợp lệ thì UNKNOWN; chỉ phát BLUR nếu **tất cả** mặt hợp lệ đang xét đều dưới ngưỡng. Một mặt rõ làm kết quả tầng này OK. Tầng policy v3 còn khắt khe hơn: mọi chủ thể chọn phải có hộp hợp lệ, rộng ≥80 và B hợp lệ, không có body chủ thể chưa đo được mặt. [Nguồn: analysis.normalized_face_blur/blur_threshold](../src/otis_culling/analysis.py), [quality_metrics.classify_face_blur](../src/otis_culling/media/quality_metrics.py), [test_normalized_face_blur_and_thresholds.py](../tests/unit/test_normalized_face_blur_and_thresholds.py).

Global blur là heuristic `global-blur-review-heuristic-v2-unvalidated`, luôn `auto_reject=False`. Input phải uint8 RGB không rỗng, cạnh ngắn ≥128; đổi grayscale, cạnh dài ≤900 INTER_AREA, float32; đo laplacian variance CV_32F và std. Phân loại:

* Sensitivity 0 → DISABLED.
* Thiếu/nonfinite số đo hoặc std<10 → UNKNOWN.
* LapVar ≥ (2+0.18sensitivity) → OK (ngưỡng mặc định 14,06).
* Cần tiếp planar residual std≥4 và local structure std≥2; nếu không → UNKNOWN.
* Đủ các điều kiện còn lại → SUSPECTED, issue BLUR_SUSPECTED_GLOBAL.

Planar fit dùng tọa độ x/y tuyến tính −1…1, trừ mean rồi bình phương tối thiểu hệ số x/y riêng; residual là std(gray−plane). Local structure là std(gray−GaussianBlur(gray, sigmaX=16)). Hai phép đo cấu trúc chỉ tính khi std≥10 và LapVar<20; 20 là ngưỡng tối đa nên vẫn đủ để thay sensitivity sau này. Mặt không phát hiện được không được lấy global blur giả thành blur mặt. [Nguồn: media/global_blur.py](../src/otis_culling/media/global_blur.py), [test_global_blur_review_warning.py](../tests/unit/test_global_blur_review_warning.py).

### 4.3 Exposure và khung nghiêng

Exposure tính trên RGB đang decode, không linearize gamma: (Y=0.2126R+0.7152G+0.0722B), fraction=mean(Y<30). Tối khi bật và fraction≥0,85. Histogram nếu yêu cầu có 256 bin từ `Y.clip(0,255).astype(uint8)`; profile replay tính fraction bằng tổng bin `[0:dark_pixel_level]` chia tổng. Bin phải integer không âm, tổng>0. Snapshot cũ thiếu histogram chỉ được dùng low_luma_fraction khi pixel_level=30; ngưỡng khác là thiếu bằng chứng. Thiếu số đo không được thay bằng 0. DARK_IMAGE không tự được phép reject. [Nguồn: exposure.py](../src/otis_culling/media/exposure.py), [decision_policy._image_rules](../src/otis_culling/culling/decision_policy.py).

Nghiêng là **đường cấu trúc của khung**, không phải pitch đầu. `frame-lines-v1-unvalidated` xử lý RGB uint8, cạnh ngắn gốc ≥48; resize INTER_LINEAR cạnh dài ≤320, cạnh ngắn sau resize≥32. Canny 65/150; từ chối nếu mật độ edge>1/3. HoughLinesP: rho 1, theta π/180, threshold=max(20,short//9), minLineLength=max(24,short//5), maxLineGap=max(4,short//24). Góc quy về ((degrees(atan2(dy,dx))+45) %90-45), chỉ giữ |angle|≤28. Xóa line trùng theo cùng trục, offset<8 px, góc lệch<3°, tối đa 64. Cần ≥3 line độc lập. Lấy median góc; line đồng thuận lệch ≤3°; confidence=tổng độ dài line đồng thuận/tổng độ dài tất cả line. Cần ≥3 đồng thuận và confidence≥0,72; góc cuối là trung bình theo độ dài. Cờ `accept_tilt` của cảnh miễn cảnh báo. Các abstention: INVALID_RGB_FRAME, FRAME_TOO_SMALL, EXCESSIVE_EDGE_DENSITY, NO_STRUCTURAL_LINES, INSUFFICIENT_INDEPENDENT_LINES, INCONSISTENT_STRUCTURAL_ANGLES. [Nguồn: pose_warning.py](../src/otis_culling/media/pose_warning.py), [test_engine_frame_tilt.py](../tests/integration/test_engine_frame_tilt.py).

## 5. Khuôn mặt, mắt và vùng che

### 5.1 Hợp đồng adapter face và BlinkCNN

MediaPipe Face Landmarker chạy IMAGE, tối đa 12 mặt, bật blendshapes và facial transformation matrices. Adapter gửi RGB uint8 SRGB của ảnh/crop trực tiếp cho Tasks; các resize/normalization nội bộ task do đúng binary task quyết định, bản hiện tại không khai báo tensor 192/256 hay tự chuẩn hóa float cho face. Tài liệu dựng lại không được thay phần nội bộ đó bằng kích thước đoán. Output mỗi mặt gồm landmark, blendshape và ma trận 4×4. Provider ghi CPU; không bật GPU delegate.

Sáu điểm mắt ban đầu:

* image-left: (33,160,158,133,153,144);
* image-right: (362,385,387,263,373,380).

V3 hoán đổi hai nhóm để nhãn left/right theo giải phẫu; Blink score cũng reversed tương ứng. EAR với sáu điểm là ((d(1,5)+d(2,4))/(2d(0,3))); rộng<1e−6 → None. Face `validity=VALID` chỉ khi cả hai mắt có khoảng cách khóe ≥4px và mọi điểm mắt nằm trong ảnh. Bounding box mặt từ min/max mọi landmark, clamp biên; `face_width_px` là độ rộng crop đang đo, có thể tăng khi đo lại nguồn, vì vậy không dùng field này để so kích thước người trong toàn ảnh.

BlinkCNN crop mỗi mắt: side=2×khoảng cách hai khóe, tâm=(khóe 0+khóe 3)/2, hình vuông PIL crop; side<4 → không đo. Resize 64×64 BILINEAR, RGB float32 chia 255, transpose rồi thêm hai trục thành **(B,T,C,H,W)=(1,1,3,64,64)** contiguous. Lấy input name đầu tiên; output đầu phải có đúng một phần tử finite, giữ **raw signed score**, không sigmoid/softmax. Sai shape/nonfinite/một crop lỗi khiến cả hai điểm không dùng được. Trung bình hai score là blink_score. ONNX CPUExecutionProvider. [Nguồn: face.py](../src/otis_culling/face.py), [test_eye_tensor_and_gating.py](../tests/unit/test_eye_tensor_and_gating.py).

Squint=max(eyeSquintLeft,eyeSquintRight) có mặt; smile=max(mouthSmileLeft,mouthSmileRight). Góc từ matrix4×4:
(yaw=deg(atan2(M_{0,2},M_{2,2})));
(pitch=deg(atan2(-M_{2,1},M_{2,2}))).
Mã mô tả đây là chỉ báo pose thận trọng, không tuyên bố phép lấy góc giống tuyệt đối ứng dụng gốc.

### 5.2 Phân loại mắt v3 theo đúng thứ tự

Ngưỡng Blink (tau(s)): s=0 → None; s1–33 →0,65; nội suy qua (33;0,65),(67;0,30),(100;−0,50). Điểm **≥tau** ủng hộ nhắm; <tau ủng hộ mở. EAR mặc định T=0,13.

`scene_eye_status` thực hiện lần lượt:

1. Tắt mắt, mặt không VALID, thiếu width finite hoặc width<40 → UNKNOWN.
2. EAR trái/phải phải finite trong [0,1], visibility cả hai CLEAR; B nếu finite mà <0,035 → UNKNOWN; bất đối xứng max(EAR)>2,3×max(0,01,min(EAR)) → UNKNOWN.
3. Head DOWN hoặc eye_gaze DOWN → HEAD_DOWN. Nếu có ngưỡng studio và pitch finite, thay điều kiện head-down bằng head≠SIDE và pitch≥studio_pitch_deg.
4. Nếu match_confidence HIGH và baseline hữu hạn trong [0,09;0,55], dùng (T'=T× clamp(baseline/0.25,0.55,1.3)); còn lại T'=T.
5. Blink “không có” chỉ khi cả hai score và average đều None. Nếu không phải hoàn toàn thiếu, cả hai score phải finite và average nếu có phải nằm giữa min/max hai score; sai → UNKNOWN.
6. Nếu min(EAR)>T': có score hợp lệ mà max(score)≥tau → UNKNOWN; còn lại OPEN.
7. Nếu chỉ một EAR>T' → UNKNOWN.
8. Cả hai EAR≤T' vẫn chưa đủ: width≥80, B finite, head FRONT, gaze CAMERA/UNKNOWN, không annotation LEFT_HAIR/RIGHT_HAIR/HAND/FLOWERS/FOREGROUND. Sai → UNKNOWN.
9. Squint và smile đều finite [0,1]. Nếu squint≥0,70 và smile≥0,5: thiếu hai score đồng thuận nhắm → SQUINT_SMILE; đủ đồng thuận nhắm → UNKNOWN, không vội kết luận CLOSED khi cười.
10. Ngoài trường hợp cười trên, hai score≥tau → CLOSED. Khi Blink hoàn toàn thiếu, reference HIGH và max(EAR)<0,45T' cũng có thể cho CLOSED ở tầng quan sát. Tầng policy tự reject vẫn yêu cầu hai score, nên nhánh reference không tự vượt gate này. Còn lại UNKNOWN.

Tổng trạng thái chủ thể theo thứ tự CLOSED, UNKNOWN, HEAD_DOWN, SQUINT_SMILE, OPEN; không có mặt → NO_FACE. V3 mặc định có snapshot chỉ lấy primary theo context; không snapshot lấy all. Mặt BACKGROUND bị bỏ khỏi tập. Mặt CLOSED nhưng significance không SUBJECT/PINNED được hạ thành UNKNOWN cho tổng ảnh. CLOSED → EYES_CLOSED, HEAD_DOWN → HEAD_DOWN_EYE, UNKNOWN → EYE_UNCERTAIN khi kiểm mắt bật; có snapshot thì SQUINT_SMILE cũng phát HEAD_DOWN_EYE. Không nên đổi nhãn này thành kết luận “thật sự cúi đầu”. [Nguồn: face_observations.scene_eye_status/classify_scene_faces](../src/otis_culling/models/face_observations.py), [test_v3_scene_subjects.py](../tests/unit/test_v3_scene_subjects.py).

Workflow2 dùng rule khác: EAR>0,13→OPEN; squint≥0,75 và EAR>0,05 có thể OPEN; blink<tau→OPEN; pitch≥20 có nhánh loại trừ; không blink/EAR>0,09→UNKNOWN; pitch≥12→HEAD_DOWN. Wrapper eye_rule2 thêm veto bất đối xứng 2,5 và xung đột squint/smile/Blink. Để tái tạo workflow 3 hiện tại phải dùng scene_eye_status, không lấy classifier legacy thay thế.

### 5.3 Chi tiết mặt, gaze và đo lại ảnh nguồn

`measure_face` tạo ROI mắt, mũi landmark(1,4,98,327,168), miệng(61,291,0,17). Crop kiểm texture mở rộng pad0,35; vùng được CLEAR khi cạnh ngắn ≥4, std grayscale≥6, tỷ lệ pixel>6 vượt 0,25 và pixel<249 vượt 0,25; riêng mắt còn cần khóe ≥10px. Đây là độ đọc được texture, không chứng minh mắt không bị vật che.

Head: nếu yaw/pitch finite, abs(yaw)≥25 → SIDE, rồi pitch≥15 → DOWN, rồi abs(yaw)≤15 → FRONT, còn lại UNKNOWN. Gaze dùng tâm iris468/473, hệ tọa độ quay theo khóe mắt. Cần rộng mắt ≥10px, khe mi≥max(3,5px;0,1×rộng). Hai vị trí iris phải có x∈[0,1], y∈[−0,1;1,10], lệch x≤0,17, lệch y≤0,20. min(y)≥0,68 → DOWN; nếu không cùng y∈[0,28;0,62] → UNKNOWN; max(x)<0,38 hoặc min(x)>0,62 → SIDE; cả x∈[0,42;0,58] → CAMERA; còn lại UNKNOWN. Chỉ head FRONT mới đánh giá gaze. Blendshape eyeLookDown hai bên ≥0,65 chuyển gaze CAMERA thành DOWN. Một mắt visibility không CLEAR làm gaze UNKNOWN, nhưng giữ `eye_gaze_measured`.

Refinement áp dụng DETECTION_ONLY hoặc face_measurement_version3 với width<80/visibility UNCERTAIN. Nguồn JPEG phải lớn hơn preview và ≤80 triệu pixel; RAW decode sensor ≤80 triệu, ratio khác preview≤0,025, grayscale32×32 std cả hai≥4 và correlation≥0,94. Ưu tiên sáu mặt có width gần 65 nhất; kích thước mặt nguồn mỗi chiều ≥42; crop mở rộng 40% mỗi bên, thumbnail512×512 Lanczos. Chỉ nhận một mặt VALID; box mới phải có rộng/cao0,65–1,5 lần box cũ và tâm lệch ≤0,25×min(w,h). Map toàn bộ ROI về nguồn, giữ face_id/significance, đặt `measurement=SOURCE_CROP`, phân loại lại. Không nhận crop không chứng minh cùng khuôn mặt. [Nguồn: subject_measurements.py](../src/otis_culling/models/subject_measurements.py), [face_detail.py](../src/otis_culling/models/face_detail.py).

### 5.4 YuNet và phân vùng tóc/tiền cảnh

YuNet chỉ chạy nếu Face Landmarker **không có landmark nào**; không bổ sung các mặt đã bị bỏ sót trong khung có vài mặt. OpenCV FaceDetectorYN tạo **từ bytes trong bộ nhớ** (`FaceDetectorYN.create("onnx", buffer, …)`, vì OpenCV trên Windows không mở được tệp có đường dẫn chứa ký tự Unicode) với size 320×320 và score threshold 0,85; resize ảnh cạnh dài ≤1440 INTER_AREA rồi setInputSize thực; RGB→BGR. Lấy tối đa 64 detection, clamp box vào [0,1]. Có box → UNKNOWN, validity UNKNOWN, DETECTION_ONLY, diagnostic FACES_LOCATED_WITHOUT_EYE_LANDMARKS, kèm SHA YuNet. Không có box → NO_FACE. Detection-only không được giả thành mắt mở. [Nguồn: face_locator.py](../src/otis_culling/models/face_locator.py).

Selfie Multiclass: chỉ nạp đúng size 16.454.560 và hash; CPU, intra/inter-op threads1. Face rộng ≥55; crop từ (x−0,65w,y−0,60h) tới (x+1,65w,y+1,8h), clamp ảnh. Resize 256×256 BILINEAR; input `input_29`, NHWC **(1,256,256,3) float32 RGB/255**. Output `Identity` lấy[0] phải (256,256,6) finite. Softmax ổn định trừ max theo lớp. Nhãn 0 background,1 hair,2 body_skin,3 face_skin,4 clothes,5 accessory.

ROI mắt có chiều cao tối thiểu 0,32×rộng mắt để tránh landmark mi nhắm sụp thành đường. ROI không trọn trong tile hoặc cạnh dưới 3 pixel lưới bị bỏ. Hair fraction=tỷ lệ pixel p(hair)≥0,75; foreign fraction=tỷ lệ max(p lớp 0,2,4,5)≥0,70. Hair≥0,30 → HAIR_OVERLAP; nếu không, foreign≥0,40 → UNCERTAIN_FOREGROUND; còn lại NO_SIGNAL. Lưu tỷ lệ round 3. Forehead riêng=(x+0,23w,y+0,07h,0,54w,0,18h); tín hiệu ở trán không làm visibility mắt/miệng/mũi thành UNCERTAIN. Tín hiệu ở các vùng mặt còn lại có làm vậy. Không gọi mọi tiền cảnh là bàn tay/bó hoa: các nguyên nhân cụ thể do annotation của người dùng. Trạng thái parser: UNAVAILABLE, DIGEST_MISMATCH, READY, MODEL_ERROR, INFERENCE_ERROR; lỗi inference bỏ session tùy chọn. [Nguồn: face_parsing.py](../src/otis_culling/models/face_parsing.py), [test_v3_face_parser.py](../tests/unit/test_v3_face_parser.py), [test_v3_semantic_hair_native.py](../tests/integration/test_v3_semantic_hair_native.py).

## 6. Cùng người, chủ thể và cử chỉ

### 6.1 Đối sánh người trong cảnh

Đây là phép đối sánh cục bộ theo appearance và vị trí, không phải hệ nhận diện danh tính toàn thư viện. Chọn anchor có nhiều face_signature nhất, tie theo asset_id. Signature6×6×3 cần std trung bình theo kênh ≥6; khoảng cách là mean(abs(delta−0,65×mean(delta)))/255. Cặp width có |log(w1/w2)|>0,48 bị loại. Chỉ ghép mutual-best với cost≤0,09, cách ứng viên tốt nhì của cả row/column≥0,025, tâm cách ≤0,10. person_id=12 ký tự đầu SHA256(anchor_asset/face_id); mặt không match có id riêng của ảnh. Track có ≥2 mẫu → HIGH, còn lại UNKNOWN.

Open-EAR baseline cần ≥3 mẫu: FRONT, VALID, hai visibility_measured CLEAR, B≥0,04, mỗi EAR0,09–0,55, maxEAR<1,7minEAR, smile<0,5, blink None hoặc<0,30. Baseline=P80 trung bình EAR, round 4. Region reference là median signature của ≥3 vùng CLEAR. Nếu có>2 region distances và một vùng distance>max(0,19;median+0,12), vùng đó UNCERTAIN. Không suy ra vật che chỉ từ khác biệt texture. [Nguồn: scene_subjects._matches/_track_faces/_measure_track](../src/otis_culling/models/scene_subjects.py).

### 6.2 Tập chủ thể và dáng đồng loạt

Scope all lấy tất cả mặt không BACKGROUND và body hợp lệ; scope primary ưu tiên PINNED, rồi SUBJECT do người dùng chỉ định. Nếu có hàng người hoặc intent GROUP thì chọn cả hàng (hoặc toàn bộ mặt). Ngoài ra body trong vùng hành động có tâm x0,16–0,84, cao≥0,18, diện tích ≥0,45 diện tích body lớn nhất được chọn; ghép mặt có head nằm trong đúng một box. Thêm người đứng cạnh có rộng mặt 0,67–1,5 lần anchor, lệch tâm ngang≤2,8w và dọc ≤1,15h. Không có body thì prominence=(sqrt(w*h)/(1+hypot(cx-.5,cy-.45)))×(1+0,22×attendance); nhân 1,10 nếu B≥0,052; chọn điểm ≥0,72 max.

Hàng người cần ≥4 mặt; median width/height; giữ mặt rộng 0,55–1,65 median, lệch cao tâm ≤1,25 median height; ít nhất max(4;75% tổng), không mặt nào rộng>1,8median; span ngang≥max(0,30;4medianWidth), gap lớn nhất ≤0,40. Không dùng face_width_px đã phóng crop cho quy tắc này.

Dáng đồng loạt cần ≥3 pitch VALID, |median pitch|≥18. Có thể xác nhận qua≥max(3;60% mặt đo được) nghiêng cùng dấu ≥25°, số mặt đo ≥50% hàng, số gaze CAMERA<50%; hoặc so hàng lân cận ≤12s, số người lệch ≤1, extents ngang/dọc lệch ≤0,08, median pitch tham chiếu|≤13 và ≥60% mặt đổi ≥17° cùng dấu. Các face_id phối hợp được giữ trong context; không phạt nhắm/cúi nhầm động tác cả hàng. [Nguồn: subject_context.py](../src/otis_culling/models/subject_context.py).

### 6.3 Người tách cụm

`spatial_group` dùng cùng loại box trên cả khung, ưu tiên body khi có và phải ghép đủ face/body; body-link không duy nhất, invalid boxes, trùng người hoặc overlap≥0,8 diện tích box nhỏ hơn → UNCERTAIN. Cần ít nhất cluster_min+1 người để có người ngoài. Body observation UNKNOWN → UNCERTAIN. Đơn vị khoảng cách là median bề ngang vai nếu có số đo đầy đủ, nếu không bề ngang thân hoặc mặt. Gap là khoảng cách Euclid giữa biên hộp theo pixel, không phải tâm.

Tạo thành phần liên thông khi gap≤median(width_i,width_j). Chỉ cụm có size≥cluster_min được xét. Xếp cụm theo (số người được SUBJECT/PINNED, số thành viên); hai cụm đứng đầu hòa → UNCERTAIN. Với cụm chính, người không protected có min gap tới cụm chia median width cụm **>cluster_gap+1e−9** mới là outsider. Có outsider → CONFIRMED; không đủ người/không vượt → CLEAR. POSSIBLE_OUTSIDER ở đây nói về vị trí, không nhận dạng khách/nhân viên hay phân loại con người. [Nguồn: spatial_group.py](../src/otis_culling/models/spatial_group.py), [test_spatial_group.py](../tests/unit/test_spatial_group.py).

### 6.4 Pose và tay: input, output, gate

VariantAnalyzer nạp đồng thời task Pose/Hand pin hash; thiếu một bộ thì toàn bộ observation UNAVAILABLE. MediaPipe input SRGB contiguous uint8, IMAGE; pose tối đa 12, detection/presence0,55; hand tối đa 2, detection/presence0,55. Cần cả hai vai11/12 visible/present≥0,55, điểm finite trong [0,1], vai cách ≥18px. Normalize pose bằng tâm vai và độ rộng vai; lưu khớp 0,11,12,13,14,15,16,23,24,25,26,27,28 có visibility. Head0 nằm trong đúng một face VALID mới gán face_index. Body region là min/max các điểm visible.

Crop tay quanh cổ tay15/16 có radius=max(22;round(shoulder_width_ratio×image_width×0,55)), cạnh ngắn ≥28. Gán hand chỉ khi wrist model cách wrist mục tiêu ≤0,45radius, gần nhất trong toàn bộ cổ tay, khoảng cách tốt nhì−tốt nhất ≥0,18radius. Palm=distance(point9,point0)≥13px; mọi điểm phải ở trong crop cách biên ≥1px. Có đúng một ứng viên mới nhận. Shape=(21 điểm−wrist)/palm. Nếu thiếu tay hoặc palm<24 và nguồn có thể nhiều pixel hơn, decode nguồn đầy đủ một lần rồi thử lại; ratio ảnh gốc/preview lệch ≤0,015. Chỉ lưu tay palm≥19. Đây không phải classifier nhãn “bắn tim/like”; khác hình ngón được so trực tiếp về sau.

Bất kỳ pose không đủ số đo hoặc số pose đạt trần 12 làm status UNKNOWN; nếu không thì MEASURED, kể cả people rỗng. Lưu summary32×32 RGB và texture abs Laplacian gray CV16S clip0…255 rồi INTER_AREA. Thời gian sống task theo worker thread; identity path,size,mtime đổi sẽ đóng task cũ và tạo mới. Lỗi có VARIANT_MODEL_UNAVAILABLE hoặc VARIANT_EVIDENCE_FAILED, không làm mất asset. [Nguồn: variant_landmarks.py](../src/otis_culling/models/variant_landmarks.py), [test_v3_scene_duplicates.py](../tests/integration/test_v3_scene_duplicates.py).

## 7. Ứng viên cảnh: pHash, màu, thời gian và embedding

### 7.1 pHash256 và chữ ký màu

pHash: grayscale_900 → resize 64×64 INTER_AREA float32 → cv2.dct → lấy góc 16×16 flatten256. Median chỉ lấy các hệ số[1:] bỏ DC khi **tính median**, nhưng bit DC vẫn có trong kết quả. Bit là coefficient>median; packbits little bitorder →32byte. Hamming là tổng bit_count(xor) từng byte; độ dài khác 32 báo PHASH256_LENGTH_MISMATCH.

Chữ ký màu gồm mean RGB rồi std RGB của frame 1600, float32. Với contiguous interleaved pixels, engine dùng einsum, trừ mean và bình phương inplace; không tự thay bằng float64 hay phép cộng integer vì có thể đổi giá trị cache. Cặp dùng khoảng cách Euclid giữa sáu số. [Nguồn: analysis.compute_phash256](../src/otis_culling/analysis.py), [engine._signature](../src/otis_culling/engine.py).

| Duplicate sensitivity | Giới hạn Hamming L |
|---|---:|
| 0 | Không ghép |
| 1–25 | 24 |
| 26–50 | 48 |
| 51–75 | 60 |
| 76–100 | 72 |

`classify_pair` trước tiên yêu cầu hash và color cùng chiều; color không finite hoặc>80 → SEPARATE. Nếu thiếu thời gian EXIF/PROVIDED hợp lệ: distance≤min(L,24), color≤30 → MATCH; nếu không distance≤min(L,48), color≤45 → AMBIGUOUS; còn lại SEPARATE. Có thời gian: gap phải finite≤10s; distance≤L → MATCH; hoặc gap≤2s,color≤35,distance≤min(72,L+16) → MATCH; hoặc color≤55,distance≤min(112,L+(48 nếu gap≤2, nếu không 16)) → AMBIGUOUS. Các cặp còn lại SEPARATE.

`scene_candidate` rộng hơn confirm: MATCH được vào cảnh; AMBIGUOUS có verifier pass **hoặc** hash≤48,color≤45 được vào cảnh; nhánh SEPARATE vẫn có thể vào nếu hash≤min(40,L),color≤30 để chấp nhận hai camera lệch đồng hồ. DINO/CLIP hỗ trợ đường ứng viên này, không có quyền xác nhận ảnh hoàn toàn thay thế cho nhau chỉ bằng cosine. [Nguồn: similarity.py](../src/otis_culling/culling/similarity.py), [test_phash256_temporal_gates.py](../tests/unit/test_phash256_temporal_gates.py).

Candidate index giữ neighborhood thời gian±10s, giới hạn quanh vị trí ±96; đồng thời chia hash thành 16 band2byte, mỗi bucket lấy±24 ID. Với cảnh v3 còn lấy±8 ID ở mọi band để xét camera lệch giờ. Scene dùng union-find nên có thể A gần B, B gần C mà A không gần C; **chỉ scene** cho phép liên thông này. Bộ trùng thật ở bước sau dùng complete-link. Scene id là S- +16hex SHA256 của asset_ids sort nối NUL; D-/M-/V- dùng cùng quy tắc. [Nguồn: groups._CandidateIndex](../src/otis_culling/culling/groups.py), [scenes.apply_scenes](../src/otis_culling/culling/scenes.py).

### 7.2 DINOv2/PCA và CLIP: tensor, vector, so sánh

Input thường từ thumbnail PNG450 đã lưu; khi thiếu thumbnail phải lấy preview sau xác thực fingerprint. Ảnh được chuyển RGB và **resize thẳng 224×224 BOX**, không crop giữa/letterbox. Chia 255 float32, chuẩn hóa từng kênh, transpose NCHW (1,3,224,224), contiguous. Kiểm ONNX có đúng một input tên pixel_values, tensor(float), rank4; adapter dùng CPU, intra_op_num_threads2.

| Model | Mean RGB | Std RGB | Output |
|---|---|---|---|
| DINO | 0,485;0,456;0,406 | 0,229;0,224;0,225 | last_hidden_state, đúng (1,257,384) |
| CLIP | 0,48145466;0,4578275;0,40821073 | 0,26862954;0,26130258;0,27577711 | image_embeds, đúng (1,512) |

DINO bỏ token CLS, unit-normalize256 token384 chiều, reshape(2,8,2,8,384), mean axes(1,3) tạo 2×2 vùng. Nếu có PCA: (region−mu) @ w.T, mu384, w32×384 float32, np.load allow_pickle=False. Unit-normalize từng vùng rồi flatten:128 chiều có PCA,1536 chiều không PCA. Norm nonfinite hoặc<1e−8 → MODEL_VECTOR_INVALID bên trong lỗi embedding. So bốn dot-product của vùng tương ứng; cần min≥0,80 **và** mean≥0,90. CLIP unit512 chiều, dot≥0,94. Mode dino-clip yêu cầu cả hai pass; không dùng score tổng có trọng số.

Identity vector=`kind/digest/otis-rgb224-box-spatial2x2-v1/pca_digest-or-no-pca`. Cache theo SHA nguồn và identity; group_embedding_profile phải bằng chính xác ở cả hai ảnh, tập key đúng, tối đa 2 model; saved_pair bắt buộc có DINO. Nếu profile đổi, xóa vector của profile cũ trước khi so. Thiếu model/PCA, hash mismatch hoặc output lỗi chỉ khiến verifier False và ghi diagnostic; không tạo vector0 hoặc coi missing là tương tự. [Nguồn: embeddings.EmbeddingAdapter/CandidateVerifier/saved_pair](../src/otis_culling/models/embeddings.py), [test_v3_installed_models.py](../tests/unit/test_installed_models.py).

## 8. Xác nhận trùng và khoảnh khắc có thể thay thế

### 8.1 Ba mức kiểm nguồn

**Family byte-identical:** signature gồm (đuôi ảnh chính,hash chính) + sorted(đuôi/hash từng companion); phải có SHA64 ký tự cho từng file. Nếu cả tuple bằng nhau → CONFIRMED, basis=source ngay, kể cả model pose chưa sẵn. JPEG giống nhưng RAW/XMP khác → REVIEW,source_conflict; tuyệt đối không bỏ RAW khác vì preview giống.

**Metadata-only raster:** chỉ khi pHash và chữ ký màu bằng chính xác mới đọc raster gốc để giảm chi phí. Chỉ JPEG/PNG nguồn chính không RAW, mode RGB/RGBA/L/LA, một frame,≤64 triệu pixel, 8bit JPEG/PNG. Xác thực file SHA và stat handle/path trước/sau. Hash channel native theo dải 128h không resize/chuyển màu; giữ size,mode,EXIF orientation1–8, ICC hash, EXIF color fields, Adobe transform; PNG giữ cả rendering chunks ngoài danh sách metadata bỏ qua. Pixel hash bằng mà các thuộc tính render khác → False → REVIEW source_conflict. Toàn bộ Raster bằng → CONFIRMED nguồn; có companion thì vẫn REVIEW source_conflict. Không decode được hoặc pixel khác → None, tiếp các gate khác. [Nguồn: pixel_identity.py](../src/otis_culling/culling/pixel_identity.py), [test_v3_metadata_pixel_duplicates.py](../tests/integration/test_v3_metadata_pixel_duplicates.py).

**Chi tiết nguồn không người:** sau những gate nhỏ, check_source_detail yêu cầu không RAW, SHA khớp,≤40 triệu pixel, cùng kích thước EXIF-upright. So từng dải 96px RGB int16; nếu trong một dải có ≥3 pixel mà max channel diff≥30 hoặc một pixel diff≥64 → không thu gọn. Không đủ dữ liệu → None. Đây là gate chống mất chữ nhỏ/đồ vật khác nhau bị hash/thumbnail bỏ qua. [Nguồn: source_detail.py](../src/otis_culling/culling/source_detail.py).

### 8.2 So strict variant bằng số đo thân/tay/mặt

Nếu chưa xác nhận nguồn, cả hai variant_observation phải version 1,status MEASURED. face_count>body_count → REVIEW. Có người thì số người phải bằng nhau, mỗi người ghép được scene_person_id HIGH duy nhất; không dựa vào thứ tự detector. Thiếu người/identity/gaze/visibility → REVIEW. Điểm khác rõ vượt ngưỡng “different” ở bất kỳ trường nào → VARIANT ngay; vùng trung gian hoặc thiếu phép đo → REVIEW.

| Dữ kiện | Cùng khi ≤ | Khác rõ khi > | Đơn vị |
|---|---:|---:|---|
| Mỗi khớp pose | 0,11 | 0,26 | Theo bề ngang vai |
| Hình 21 điểm tay, mỗi bên | 0,15 | 0,34 | Theo chiều dài palm |
| Smile | 0,10 | 0,25 | Blendshape |
| Squint | 0,12 | 0,30 | Blendshape |
| EAR trái/phải | 0,035 | 0,075 | Tỷ số |
| Pitch | 4° | 10° | Góc |
| Yaw | 5° | 13° | Góc |

Khoảng cách vector là max L2 theo điểm. Pose cần các khớp 11–16; code kiểm union rồi từng điểm nên thiếu điểm ở một phía vẫn không chứng minh cùng. Hai gaze đã biết khác nhau → VARIANT. Face cần VALID và mắt trái/phải,miệng,mũi đều CLEAR; bất định giữ để so.

Frame summary cần cùng size và đúng 4096byte mỗi phía. Tính abs difference32×32×4: mean, percentile99 của max bốn kênh mỗi pixel, peak. mean>10 hoặc tail>45 → VARIANT. Có người, các ngưỡng chấp nhận là (4;19;42); không người là (1,4;6;12). Vượt một ngưỡng chấp nhận → REVIEW. Không người chỉ được xác nhận khi eye_status cả hai NO_FACE và check_source_detail=True. Pass tất cả → CONFIRMED. [Nguồn: variants.compare_variants/_compare_people](../src/otis_culling/culling/variants.py).

### 8.3 Khoảnh khắc biên tập: giới hạn rộng có kiểm nguồn

Khoảnh khắc MOMENT là quyết định hai ảnh lân cận có thể dùng một ảnh để giao, không đồng nghĩa byte/raster trùng. Đường này bật theo profile và có thể nới strict comparison, nhưng phải chứng minh chủ thể/hành động bằng pixel nguồn.

| Style | Gap tối đa giây | Radius tile px | Median corr tối thiểu | P12 corr vùng giữa tối thiểu |
|---|---:|---:|---:|---:|
| strict | 2 | 4 | 0,91 | 0,76 |
| balanced | 5 | 7 | 0,83 | 0,59 |
| compact | 8 | 9 | 0,77 | 0,51 |

Không chạy nới nếu basis source/source_conflict, khác root, có companion, timestamp không EXIF/PROVIDED hoặc ≤0, nguồn stale/pair conflict/cache stale. Strict VARIANT ở vùng face/hand được giữ nguyên, không “cứu” bằng tương đồng toàn ảnh. Preview đọc từ **đúng file có SHA đã đo**, stat trước/sau; chỉ JPEG/PNG một frame và MPO chứng minh frame chính cùng các thumbnail phụ lệ thuộc. Draft/thumbnail đứng đúng chiều tối đa 640 BILINEAR. Không lấy thumbnail lưu từ nguồn chưa xác thực để làm chứng cứ.

Face gate:

* Mutual-nearest geometry tâm ≤0,09, detector order không ảnh hưởng. Mặt quan trọng không ghép được → REVIEW. Ở khung rộng tự nhiên có thể bỏ mặt rất nhỏ ở mép; mặt rộng ≥0,045, PINNED hoặc intent GROUP vẫn bắt buộc.
* Một hàng đổi giữa dáng đứng và chuyển động đồng loạt → VARIANT body.
* Head/gaze đã biết đổi hướng → VARIANT face; |delta pitch|>10 hoặc |delta yaw|>13 → VARIANT.
* Với strict/balanced/compact, giới hạn thay ratio h/w miệng lần lượt 0,058/0,078/0,12; delta smile>3×giới hạn cũng là VARIANT. Nếu ratio miệng chỉ vượt trong khoảng (limit;1,55limit), kiểm crop miệng: corr≥0,87, residual90≤28, bright-fraction delta<0,045 có thể bỏ veto do rounding.
* Có manual_obstruction ở một mặt → REVIEW. Mặt quá nhỏ<0,043 bề ngang khung chỉ xét chi tiết nếu cả hai face VALID,width≥80 nhờ crop.

Body gate:

* Body được chỉ định, nằm trong context hoặc intent GROUP phải được bảo vệ kể cả ở mép. Body không ghép được có region corr<0,89 hoặc residual>24 → VARIANT; được nominated hoặc không có pixel kiểm → REVIEW.
* Hình tay đổi>0,32×scale (scale0,78/1/1,18 theo style) và không có pixel ổn định corr≥0,89/residual≤28 → VARIANT hand.
* Cả khuỷu và cổ tay cùng đổi>0,60×scale → VARIANT body. Ngoại lệ chỉ một người có vai co phối cảnh<4,5% chiều ngang: hai khớp phải dịch ≤0,025, patch tại cả hai vị trí corr≥0,95,residual≤14 và không gần biên.
* Chủ thể cần giữ ở ngoài vùng trung tâm (x0,23–0,77,y0,15–0,87) được kiểm vùng riêng; thiếu pixel→REVIEW, corr<0,89/residual>24→VARIANT.

So vùng: crop≥6px; resize 32×24 LINEAR, std gray≥7; template bên trái bỏ 2px viền, matchTemplate TM_CCOEFF_NORMED tìm dịch nhỏ trong ảnh phải; residual=P90(abs(delta−median(delta))). Bright fraction đo vùng[5:19,5:27], pixel minRGB>125 và rangeRGB<40. Các test “người mới vào mép khung”, “chữ/đồ vật đổi”, “nụ cười khác”, “cử chỉ tay khác” phải giữ các veto này.

So toàn ảnh: hai cạnh ngắn ≥80, ratio khung lệch ≤0,025; resize cạnh dài 200 INTER_AREA; max chênh mean RGB≤24. Lưới tile 20×20 bước 20 từ vị trí 4, chỉ tile std≥7; match theo radius. Cần ≥8tile textured và ≥3tile vùng giữa. Tile vùng giữa corr<0,53 cùng P85(abs pixel residual)>55 là local_change. Khi local_change, trả REVIEW; basis action_conflict nếu median≥0,90 và P12≥0,70, nếu không basis landmarks. Nếu strict đã VARIANT body, muốn nới phải median≥max(0,94;style) và low≥max(0,85;style). Đủ median/low/color, có người/mặt, không veto → MOMENT, basis=verified_source_tiles. [Nguồn toàn bộ gate: moments.py](../src/otis_culling/culling/moments.py), [test_editorial_moments033.py](../tests/integration/test_editorial_moments033.py).

### 8.4 Tạo bộ complete-link, chặn nối chuỗi giả

Trong mỗi cảnh, `refresh_scene_variants` gom family byte-identical trước; nguồn ghép được bảo vệ đứng riêng PROTECTED. Thử family mới với **từng** family trong cluster hiện có, chỉ thêm khi tất cả cặp CONFIRMED/MOMENT. Không suy A~C từ A~B~C. Nếu tổng so của family mới vượt 96, giữ REVIEW và lý do loạt dài; exact family đã gom không tốn lại mọi bản copy. Mode moment sort family theo capture time rồi id, duyệt cluster từ gần nhất.

Cluster>1 thành viên nhận set_id D- nếu strict, M- nếu có một cặp verified_source_tiles. Trong bộ hỗn hợp lưu family/comparisons để khi người dùng đổi đại diện, mỗi spare có thể đổi giữa CONFIRMED và MOMENT theo quan hệ trực tiếp với đại diện mới. Cluster đơn có thể SCENE, VARIANT, REVIEW; một REVIEW vì **thiếu dữ liệu** chưa tự đẩy ảnh vào hàng cần duyệt nếu profile fallback keep. Review conflict có bằng chứng hành động khác mới là tín hiệu mạnh hơn.

Hàng ≥4 người có ca đổi riêng một người được tìm ảnh đối chiếu: timestamp/root/source đáng tin, không companions; window tối đa±24 frame trong span style, tối đa 4 đối chứng đã thử; số mặt bằng, shift hàng ≤0,08 và residual shift mỗi người<median mặt. Cần ít nhất 3control vùng mặt, control median corr≥0,91, target<0,83; gap correlation>3×max(0,02,MAD), residual target−median≥3×max(2,MAD). Đây là `row_pose_alternative` tạo review_conflict; không dùng sự mờ toàn hàng làm bằng chứng một người đổi biểu cảm. [Nguồn: scenes.refresh_scene_variants](../src/otis_culling/culling/scenes.py), [portrait_rank.row_pose_alternatives](../src/otis_culling/culling/portrait_rank.py).

## 9. Xếp hạng, “bố cục đẹp” và chính sách đại diện bản hiện tại

### 9.1 Thứ tự xếp hạng kỹ thuật

`rank_group` chỉ xét mặt VALID, không BACKGROUND; với editorial chỉ xét subject_context.face_ids. Mỗi ảnh dùng median B của mặt hợp lệ, metric FACE; thiếu B thì dùng sharpness toàn ảnh, metric FRAME. Không cộng FACE và FRAME vào chung đơn vị.

Khóa sort tăng dần chính xác:
`(already_rejected, closed_count, portrait_penalties, metric!=FACE, uncertain_visibility_count, -pose_score, portrait_preference_tuple, -sharpness, -frame_sharpness, asset_id)`.

* already_rejected là auto_keep=False từ kỹ thuật, trừ cờ GROUP_WAS_KEPT hoặc editorial representative_eligible.
* closed_count tính scene_eye_status của mặt đủ rộng 40; coordinated_motion bỏ phạt này. Với editorial, bilateral_blink_vote phạt thêm mặt FRONT/VALID,width≥80, eyes CLEAR, gaze không SIDE/DOWN, hai EAR≤minimum_openness và cả Blink≥tau.
* visibility_count chỉ áp intent GROUP/PORTRAIT, đếm UNCERTAIN của hai mắt và miệng.
* pose_score: hàng tạo dáng ưu tiên tỷ lệ mặt OPEN/FRONT/gaze CAMERA; dáng đồng loạt ưu tiên |median pitch| của ≥3 mặt để chọn đỉnh động tác.
* row_pose_penalties so cùng người đã từng OPEN/FRONT; nếu crop face khác corr<0,53 và residual>28 thì phạt người chưa camera-ready. NATURAL/REPORTAGE được chỉ định rõ không bắt buộc cả hàng nhìn máy.
* close_alternative=True khi cùng các điều kiện trước metric và sharpness≥95% tấm đầu; đây là cờ so gần hòa, không một xác suất đúng.

Profile representative=first thay thứ tự bằng captured_at (0 chuyển infinity), relative_path,asset_id. [Nguồn: ranker.py](../src/otis_culling/culling/ranker.py), [portrait_rank.py](../src/otis_culling/culling/portrait_rank.py).

### 9.2 Ưu tiên chân dung sạch hiện tại và bảo vệ trước “ưu tiên cười”

`clean_portrait_preferences` chỉ hoạt động workflow 3 có policy, representative=quality, **tất cả** ảnh có source giao được, override=None, không merge_protected, representative_eligible=True. `portrait_preferences` yêu cầu cùng bộ scene_person_id ở mọi ảnh; mỗi người HIGH, SUBJECT/PINNED, VALID,width≥40, eye_status OPEN hoặc SQUINT_SMILE, cả mắt và miệng CLEAR. Context không có body chưa đo, không coordinated_motion. Một ảnh khác người/thiếu người/che miệng làm vô hiệu ưu tiên này cho cả bộ.

Từng metric tính trung bình theo đúng bộ người, rồi chia tier: sort score giảm; nếu best của tier hiện tại−score>tolerance thì mở tier mới và đặt best mới. Điểm chênh nhỏ không tạo ưu thế:

| Ưu tiên | Score càng cao càng tốt | Tolerance |
|---|---|---:|
| Biểu cảm | max(0,smile−0,45) | 0,10 / số người |
| Chi tiết mắt | mean(abs diff dọc)+mean(abs diff ngang) của eye crop gray resize 40×12 BILINEAR | 1,5 |
| Fallback chi tiết | normalized_face_blur nếu không đủ eye crop cho cả bộ | 0,04 |
| Sáng mặt | −max(0,15−luma,luma−0,88,0) | 0,03 / số người |
| Biên khung | 1 nếu min(x,y,1−x−w,1−y−h)≥0,01, ngược lại 0 | 0 |

Eye crop nhận Base64 chuỗi ≤65.536 ký tự, JPEG width 32–156,height 8–64. Bất kỳ người nào thiếu metric thì bỏ metric đó cho mọi ảnh, không điền mức tốt giả. Nếu tiers biểu cảm đã phân biệt từng ảnh hoàn toàn thì tuple chỉ có expression; nếu không tuple=(expression,detail,lighting,framing). Score smile≤0,45 đều 0, tránh activation trung tính thắng ánh sáng rõ hơn. Tuple này đứng sau các veto/chất lượng ở sort trên nhưng trước scalar sharpness.

Bản hiện tại không có model thẩm mỹ bố cục toàn cục, không rule một phần ba/symmetry có học. “Bố cục” thực hiện bằng kiểm thay khung, vị trí chủ thể/biên1%, tilt, và bằng chứng tư thế/ánh sáng mặt. Không nâng lời mô tả này thành bộ chấm đẹp chuyên nghiệp. [Nguồn: portrait_preference.py](../src/otis_culling/culling/portrait_preference.py); [các ca test_clean_portrait_selects_smiling_subject_over_sharper_background, test_tied_expression_prefers_resolved_eye_detail, test_portrait_choice_respects_explicit_first_manual_and_unknown_subjects, test_weak_expression_noise_does_not_outweigh_clearly_better_light](../tests/integration/test_editorial_moments033.py).

### 9.3 Một đại diện sạch, kể cả override cũ

`has_deliverable_source`: status OK, không pair_conflict/PAIR_CONFLICT, không METRICS_CACHE_STALE_REANALYZE, không source_requires_reanalysis. `resolve_set` sort theo machine_rank/id; lấy manual keep đầu tiên trong ảnh giao được, nếu không lấy ảnh không bị manual reject và representative_eligible. Không có đại diện: ALL_REJECTED nếu tất cả override=False, còn lại NO_USABLE_REP.

Bộ **clean** khi mọi thành viên giao được, không merge_protected, mọi thành viên đủ điều kiện representative (fallback original_auto_keep nếu field chưa có). Khi clean và có đại diện, `single_clean_pick=True`: ảnh không phải đại diện bị reject **trước** override=True và trước rule giữ spare. `visible_override` che override=True cũ ở spare. Bấm Giữ một spare phải cập nhật quan hệ cả bộ và chuyển đại diện bằng giao dịch, không chỉ set một cờ trên hàng ảnh. Chọn nhiều override=True ở snapshot sạch không tạo nhiều ảnh giao; nếu không clean, mới có ngoại lệ MULTIPLE_KEPT. Manual reject còn nguyên; bỏ toàn bộ không ép giữ một ảnh.

Test quyết định: `test_clean_confirmed_set_reports_one_representative_with_keep_spares_profile` đặt action CONFIRMED_DUPLICATE=keep nhưng vẫn chỉ một đại diện. Test UI `test_clean_set_selects_one_and_filters_retain_the_link` tạo hai override=True, resolve→keep/reject; bấm Giữ tấm hai đổi cả 2record, Undo khôi phục. Không được phát biểu đơn giản “manual luôn thắng mọi thứ” cho bản hiện tại. [Nguồn: scenes.resolve_set](../src/otis_culling/culling/scenes.py), [core._clean_spare/visible_override/policy_disposition](../src/otis_culling/core.py), [test_review_evidence_rc2.py](../tests/ui/test_review_evidence_rc2.py).

Quota 30%/count3 chỉ điều khiển nhánh legacy workflow 2: keep_quota=clamp(ceil(n*p/100),1,n) hoặc count. Workflow3 xác nhận bộ theo một đại diện; không áp 30% vào clean confirmed set. Cảnh gồm nhiều biến thể có thể giữ nhiều ảnh vì chúng thuộc các set khác nhau hoặc chưa đủ bằng chứng thay thế.

## 10. Profile có tên và phép quyết định cuối

### 10.1 Ma trận mặc định của ba mode

Tất cả rule factory enabled=True, fallback=keep. Ma trận dưới là action khi rule đủ bằng chứng và áp dụng vào ý đồ; còn gate cụ thể ở mục 10.2. Chế độ tự động không tự biến mọi cảnh báo thành lỗi bị loại.

| Rule | Thận trọng / cautious | Ít duyệt / less_review | Tự động / automatic |
|---|---|---|---|
| EYE_UNCERTAIN | review | keep | keep |
| HEAD_DOWN_EYE | review | keep | keep |
| EYES_CLOSED | review | review | reject |
| BLUR | review | review | reject |
| BLUR_SUSPECTED_GLOBAL | review | keep | keep |
| DARK_IMAGE | review | keep | keep |
| TILT_WARNING | review | keep | keep |
| AWAY_FROM_CAMERA | review | review | keep |
| FACE_REGION_UNCERTAIN | review | review | keep |
| FACE_NOT_VISIBLE | review | review | keep |
| POSSIBLE_OUTSIDER | review | review | keep |
| SIMILAR_REVIEW | review | review | review |
| CONFIRMED_DUPLICATE | reject | reject | reject |
| SAME_MOMENT | reject | reject | reject |
| FACE_CHECK_UNAVAILABLE | technical | technical | technical |

Profile tùy chỉnh lưu delta so factory của mode, id UUID, version tăng; tên unique không phân biệt hoa/thường, tên factory được bảo vệ. Mỗi run có snapshot độc lập; đổi profile ở kho không sửa lén phiên cũ. Version khác khi sửa/xóa phải báo “Gu đã thay đổi”. [Nguồn: otis_profiles.py](../src/otis_culling/otis_profiles.py), [test_decision_profiles032.py](../tests/test_decision_profiles032.py).

### 10.2 Bằng chứng đủ, fallback và các veto quan trọng

`evaluate` chỉ chạy khi workflow 3 và có decision_policy. Nó tính lại dark/tilt từ raw evidence, lấy các issues thuộc _REVIEW_WARNINGS, bổ sung quan hệ và lỗi bộ đo. Với từng code sort theo tên: xác định sufficient, applies, action hoặc fallback; disabled vẫn có dòng giải thích nhưng không vào winner.

* **BLUR:** chọn đúng subject_scope/context; significance SUBJECT/PINNED; phải không có unmeasured_body_ids, mọi chủ thể VALID,width≥80,hộp finite trong [0,1], B trong [0,threshold). Nếu thiếu bất kỳ chủ thể không đủ kết luận cả nhóm mờ.
* **EYES_CLOSED:** mỗi affected face không thuộc coordinated_face_ids; VALID,width≥80,hộp hợp lệ, hai Blink finite, scene_eye_status=CLOSED. Không lấy mắt một người nền để loại ảnh.
* **Provider review-only:** flag review_only hoặc diagnostic tiền tố MODEL_REVIEW_ONLY / MODEL_PROVIDER_UNCALIBRATED_REVIEW_ONLY / OFFICIAL_MODEL_RESEARCH_ONLY không tự được reject. Muốn reject cần context.face_ids tồn tại, mọi affected nằm trong đó. BLUR cần thêm BLUR_SUSPECTED_GLOBAL. EYES_CLOSED cần ít nhất một affected face có facial_measurement_version3,eye_rule2 và measurement SOURCE_CROP hoặc comparison_asset_id. Không đạt thì action reject được đổi thành review.
* **EYE_UNCERTAIN:** khi có context, chỉ sufficient với mặt chọn UNKNOWN nhưng readable: VALID,width≥80,FRONT,gaze không DOWN/SIDE,B≥0,035,hai eyes CLEAR, EAR và Blink finite. Xung đột phải là (minEAR>ngưỡng chung và minBlink≥tau) hoặc (maxEAR≤ngưỡng chung và maxBlink<tau). Một vùng không đo được đơn thuần đi fallback.
* **FACE_REGION_UNCERTAIN:** cần annotation HAND/FLOWERS/FOREGROUND/LEFT_HAIR/RIGHT_HAIR; hoặc semantic mắt/mũi/miệng HAIR_OVERLAP/UNCERTAIN_FOREGROUND; hoặc intent GROUP có comparison_asset_id và visibility UNCERTAIN. Forehead riêng không đủ.
* **FACE_NOT_VISIBLE:** chỉ sufficient khi intent GROUP, body_id đang chọn và có ảnh đối chiếu thấy mặt của chính người đó. Chụp lưng trong cảnh tự nhiên không mặc định trở thành việc phải duyệt.
* **POSSIBLE_OUTSIDER:** sufficient chỉ khi spatial_group.status CONFIRMED. UNCERTAIN có thể tạo entry nhưng dùng fallback.
* **SIMILAR_REVIEW:** cần review_conflict đo được hoặc context.eye_alternative; relation REVIEW do model thiếu dữ liệu không tự đủ.
* **AWAY_FROM_CAMERA:** chỉ applies khi intent GROUP. HEAD_DOWN_EYE trong mode cautious cũng chỉ applies GROUP; các mode khác theo rule của chúng. Không applies dùng fallback.
* **Thiếu bộ đo:** status OK và kiểm eye/blur đang bật mà eye_status UNAVAILABLE hoặc face_count>0 nhưng không face_observations → FACE_CHECK_UNAVAILABLE và needs_reanalysis FACE_MEASUREMENTS. Các model worker lỗi explicit cũng tạo issue này. NO_FACE là kết quả đo, không phải MODEL_UNAVAILABLE.
* **STALE:** diagnostic METRICS_CACHE_STALE_REANALYZE thêm STALE_MEASUREMENTS và ép technical.

Ngay cả rule được sửa reject, mã chỉ cho reject đủ bằng chứng đối với EYES_CLOSED, BLUR, POSSIBLE_OUTSIDER, CONFIRMED_DUPLICATE, SAME_MOMENT; các code khác bị đổi keep. Thiếu bằng chứng mà chọn reject cũng bị đổi keep. Sau lọc rule enabled, winner theo priority **technical > review > reject > keep**, không theo thứ tự màu nhãn. CONFIRMED_DUPLICATE/SAME_MOMENT tách khỏi winner để xử lý spare. Nếu chỉ các keep không đủ/applies=False thì winner NO_CONFIRMED_DEFECT; coordinated_motion với action keep nhận COORDINATED_POSE. Lưu mọi rule/action/sufficient/applies/enabled, needs_reanalysis, subject_regions, profile, moment_action, duplicate_action. SHARP_SUBJECT chỉ thêm khi toàn bộ context face đủ đo và B≥threshold, không có unmeasured body. [Nguồn: decision_policy.py](../src/otis_culling/culling/decision_policy.py), [test_named_policy_outcomes.py](../tests/integration/test_named_policy_outcomes.py).

Eye-alternative cho nheo/cười có Blink đồng thuận nhắm là đề nghị **so biểu cảm**, không gán chắc CLOSED: mặt UNKNOWN,width≥80,B≥0,035,FRONT,smile≥0,5,squint≥0,70,EAR≤ngưỡng,hai Blink≥tau,clear,không obstruction,không coordinated_motion. So tối đa±8 frame,≤5s; peer chưa bị manual reject, nguồn OK, cùng người mutual match, OPEN/FRONT,smile≥0,5,delta smile<0,25,pitch≤8,yaw≤10 và minEAR peer>1,6maxEAR hiện tại. Lưu asset_id/face_id/box của cả hai để mở đối chiếu. [Nguồn: scene_subjects._link_open_eye_alternatives](../src/otis_culling/models/scene_subjects.py).

### 10.3 Thứ tự kết quả cuối tuyệt đối

`policy_disposition` phải giữ thứ tự sau để UI, bộ lọc, thống kê và danh sách chuyển tệp đồng nhất:

1. status≠OK → technical với reason status.
2. source_requires_reanalysis → technical,STALE_SOURCE.
3. PAIR_CONFLICT → source.
4. Spare của single_clean_pick và override không phải False → reject,SAME_MOMENT/CONFIRMED_DUPLICATE.
5. Có override → keep/reject,MANUAL.
6. merge_protected → keep,MERGE_PROTECTED.
7. NO_USABLE_REP → action/winning của policy.
8. MOMENT: tấm auto_keep có đại diện → keep,REPRESENTATIVE_MOMENT; spare có đại diện giữ technical/reject kỹ thuật nếu có, còn lại moment_action; thiếu đại diện về policy.
9. CONFIRMED: auto_keep→keep, còn lại duplicate_action.
10. Ảnh khác → action/winning của policy.

Legacy không policy khác ở UNREADABLE→False và các review warnings. Vì vậy replay snapshot cũ cần workflow_version, không áp một mapping mù cho mọi phiên. [Nguồn: core.policy_disposition/review_outcome/disposition](../src/otis_culling/core.py).

### 10.4 Danh mục tín hiệu, vùng và màu

Một ảnh có thể mang nhiều issues và nhiều vùng ở nhiều người. Không làm mất danh sách vì chỉ có một border. `policy_result.subject_regions` lưu từng BLUR/EYES_CLOSED với face_id/box khi rule bật; `face.review_regions` lưu che khuất từng mắt/mũi/miệng hoặc cả mặt, hướng nhìn; `unlocated_faces` giữ body region; relation giữ peer/region/person. Vẽ hình chỉ từ tọa độ đo hợp lệ, không tạo box lỗi ngẫu nhiên cho toàn ảnh.

| Code/nhóm | Ý nghĩa và giới hạn vùng | Màu badge hiện có |
|---|---|---|
| DUPLICATE | Bộ đã xác nhận; liên kết đại diện; không tự tạo face ROI | #F2C94C |
| SAME_MOMENT | Spare/đại diện cùng khoảnh khắc; không suy là lỗi mắt | #D7BA70 |
| BLUR | Độ nét mặt/chủ thể đo được thấp | #F28A4B |
| BLUR_SUSPECTED_GLOBAL | Nghi mờ toàn khung, heuristic chưa kiểm chuẩn | #EDB75A |
| EYES_CLOSED | Bằng chứng mắt, cần hiểu qua policy | #EF5350 |
| HEAD_DOWN_EYE | Cúi/nhìn xuống hoặc nhóm nheo khi cười | #A47AF4 |
| EYE_UNCERTAIN | Thiếu/bất đồng phép đo mắt | #D99758 |
| FACE_CHECK_UNAVAILABLE | Bộ đo đã yêu cầu không chạy được | #D99758 |
| TILT_WARNING | Đường cấu trúc khung vượt ngưỡng | #D9A65C |
| DARK_IMAGE | Fraction tối vượt ngưỡng; không face box | #66A6DF |
| FACE_REGION_UNCERTAIN | Một/nhiều vùng mặt mờ thông tin/che | Fallback #8B919B |
| FACE_NOT_VISIBLE | Body có, chưa gán face | Fallback #8B919B |
| AWAY_FROM_CAMERA | Head hoặc gaze lệch, tùy ý đồ | Fallback #8B919B |
| POSSIBLE_OUTSIDER | Gap với cụm chính, không danh tính người | Fallback #8B919B |
| UNREADABLE | Không đọc được nguồn | #9C9C9C |
| RAW_UNSUPPORTED | Đường RAW không có kết quả decode | #8B919B |
| PAIR_CONFLICT | Ghép family nguồn chưa rõ | Fallback #8B919B |

Thứ tự `ISSUE_ORDER` của badge: DUPLICATE,BLUR,BLUR_SUSPECTED_GLOBAL,EYES_CLOSED,HEAD_DOWN_EYE,EYE_UNCERTAIN,TILT_WARNING,DARK_IMAGE,UNREADABLE,RAW_UNSUPPORTED; code chưa có trong tuple đứng sau theo alphabet. SAME_MOMENT có màu riêng nhưng không được chèn vào tuple cũ. `dominant_issue` lấy badge đầu. Positive mặc định xanh#82D2AC. Đây là màu/ưu tiên **issue presentation**, không thay thế priority technical/review/reject/keep, cũng không tự xác định viền chọn/focus/hover. Mã UI và đặc tả UI là chuẩn cho các trạng thái viền khác. [Nguồn: issue_presentation.py](../src/otis_culling/desktop/issue_presentation.py), [detail_overlay.py](../src/otis_culling/desktop/detail_overlay.py).

## 11. Trợ lý so ảnh đã gỡ

Luồng lọc OTIS sử dụng các model đo ảnh được mô tả ở trên. Các kết quả thử nghiệm cũ nằm trong hồ sơ nghiên cứu V12.

## 12. Tái phân loại, lỗi và kiểm chứng khi dựng lại

### 12.1 Tính lại ngưỡng không đánh mất bằng chứng

`CachedReclassifier.reclassify` deepcopy record, bỏ policy_result/burst_v3/rank/group cũ, giữ override. Nếu model identity hoặc source mismatch thì bỏ face_evidence,face_count/regions,eye_status UNKNOWN và METRICS_CACHE_STALE_REANALYZE. Source đổi còn xóa pHash,color,sharpness,thumbnail,quality; workflow 3 có policy đặt source_requires_reanalysis=True. Model đổi riêng vẫn có thể giữ exposure/frame-tilt độc lập.

Khi evidence face-observations-v1 còn khớp thì phân loại lại từ EAR/Blink/visibility/B; global blur và darkness từ raw metric, tilt từ frame measurement. Sensitivity 0 xóa issue tương ứng. Review-only provider không tự làm auto_keep=False từ face issue legacy; named policy đánh giá lại gate corroboration sau đó. Embedding replay dùng CandidateVerifier(cached_only=True), chỉ lấy vector profile khớp.

Tên module ghi “without decoding” nhưng đường v3 vẫn có thể đọc/hash/decode nguồn qua raster identity, source-detail và moments khi dựng lại nhóm. Phát biểu chính xác là **không cần chạy lại neural inference để đổi ngưỡng**, không phải tuyệt đối không chạm nguồn. Mọi quyết định cuối vẫn cần freshness và geometry đúng; sửa ngưỡng không chữa một model bị thiếu hoặc bằng chứng stale. [Nguồn: reclassify.py](../src/otis_culling/workflows/reclassify.py), [reclassification_evidence.py](../src/otis_culling/workflows/reclassification_evidence.py), [test_raw_metric_reclassification.py](../tests/integration/test_raw_metric_reclassification.py), [test_reclassification_evidence.py](../tests/integration/test_reclassification_evidence.py).

Học gu cũ không được xếp hạng tự động bằng cách giả định có model. Luồng studio logistic cho rescue/rank là gợi ý ở UI; nhánh có tác động cài đặt phân tích mới là studio_pitch_deg khi đã đủ bằng chứng học. Các gate học và phiên độc lập được mô tả trong đặc tả kiến trúc; chúng không được thay rule mắt nêu trên bằng nhãn “AI tự học” không có threshold.

### 12.2 Failure matrix để không tạo số đo giả

| Nhóm | Code/trạng thái | Hành vi thực hiện |
|---|---|---|
| Manifest | MODEL_UNAVAILABLE, MODEL_MANIFEST_MISSING, MODEL_MANIFEST_INVALID, MODEL_LICENSE_UNVERIFIED, MODEL_LICENSE_EVIDENCE_MISSING, MODEL_HASH_MISMATCH | Không nạp model; requested face check v3 đưa issue lỗi bộ đo và chính sách technical |
| Provider | MODEL_PROVIDER_UNAVAILABLE, FACE_MODEL_ERROR:<type> | Trả UNKNOWN/UNAVAILABLE, không điền score 0 hoặc OPEN |
| Isolated worker | MODEL_WORKER_CANCELLED, MODEL_WORKER_TIMEOUT, MODEL_WORKER_TERMINATED, MODEL_WORKER_EXCEPTION, MODEL_WORKER_CLOSED | Kết quả không có face measurement; giữ failure của instance, dừng child có giới hạn |
| Adapter advisory | MODEL_PROVIDER_UNCALIBRATED_REVIEW_ONLY, MODEL_REVIEW_ONLY_NO_AUTO_REJECT, OFFICIAL_MODEL_HASH_VERIFIED_RESEARCH_ONLY | Đây là giới hạn quyền quyết định, không phải chứng minh model hỏng |
| Blink | Không session, crop không đủ, output≠1scalar finite, lỗi ONNX | Score None; ghi warning logger; không bảo đảm có diagnostic ảnh riêng cho mỗi lỗi Blink |
| YuNet | Không đúng hash hoặc cv2.error | Không box fallback; không dựng box giả |
| Parser | UNAVAILABLE, DIGEST_MISMATCH, MODEL_ERROR, INFERENCE_ERROR | Không semantic evidence; lỗi inference bỏ session tùy chọn |
| Pose/hand | VARIANT_MODEL_UNAVAILABLE:<type/name>, VARIANT_MODEL_UNAVAILABLE:MODEL_DIGEST_MISMATCH:<name>, VARIANT_EVIDENCE_FAILED:<type> | variant observation UNAVAILABLE/UNKNOWN; không dùng để confirm strict |
| Embedding | MODEL_PROFILE_MISMATCH, MODEL_PCA_HASH_MISMATCH, MODEL_PCA_INVALID, MODEL_EMBEDDING_FAILED:<type>, EMBEDDING_IMAGE_UNAVAILABLE | Không vector; verifier False; diagnostic lưu trong record |
| Pixel/nguồn | SOURCE_CHANGED_DURING_ANALYSIS, FULL_SOURCE_ORIENTATION_UNCERTAIN, RAW_DECODER_NOT_INSTALLED, RAW_PREVIEW_UNAVAILABLE:<type>, IMAGE_READ_FAILED:<type> | Không suy quyết định từ pixel khác nguồn; trạng thái lỗi/abstention tùy tầng |
| Cache | METRICS_CACHE_STALE_REANALYZE, source_requires_reanalysis | Gỡ bằng chứng cũ, technical; cần phân tích lại |

Face inference chạy child multiprocessing spawn riêng, nhận metadata qua pipe và RGB qua shared memory. Input giới hạn 64MiB, uint8HxWx3 nonempty. Startup timeout 30s, inference15s, poll0,05s có cancel. Close cooperatively join2s; nếu còn sống terminate1s rồi kill1s. Shared memory luôn close/unlink. Đây là thiết kế để native crash/hang không giết Qt, không phải chạy nhiều face-model theo mỗi ảnh. [Nguồn: isolated_face.py](../src/otis_culling/models/isolated_face.py), [test_isolated_face_worker.py](../tests/integration/test_isolated_face_worker.py), [test_cooperative_model_shutdown.py](../tests/integration/test_cooperative_model_shutdown.py).

### 12.3 Bộ đối chứng tối thiểu cho bản viết lại

Các ca dưới là yêu cầu regression rút trực tiếp từ implementation/test, không phải báo cáo một lần chạy cụ thể:

| Phần | Kết quả phải giữ | Nguồn thử |
|---|---|---|
| pHash, EXIF, RAW | Đúng bitorder, hướng, family, không mất nguồn decode lỗi | [pHash temporal](../tests/unit/test_phash256_temporal_gates.py), [RAW camera](../tests/integration/test_real_raw_camera_e2e.py) |
| Mắt | Tensor1×1×3×64×64, signed Blink, hai mắt, nheo/cười/down/occlusion không loại quá mức | [eye tensor](../tests/unit/test_eye_tensor_and_gating.py), [scene subjects](../tests/unit/test_v3_scene_subjects.py) |
| Chính sách | Review thắng reject, threshold equality, thiếu data dùng fallback, crop có corroboration khác review-only thuần | [named policy](../tests/integration/test_named_policy_outcomes.py) |
| Cảnh/biến thể | Không collapse tay khác, nguồn khác, người mép mới, body chưa đo; không nối chuỗi giả | [scene duplicates](../tests/integration/test_v3_scene_duplicates.py), [editorial moments](../tests/integration/test_editorial_moments033.py) |
| Raster | Metadata đổi có thể cùng raster; orientation/profile/alpha/geometry khác không được collapse | [metadata pixel duplicates](../tests/integration/test_v3_metadata_pixel_duplicates.py) |
| Portrait bản hiện tại | Cười rõ thắng nền nét; mắt/ánh sáng/biên phá hòa; unknown person/che/override/first vô hiệu ưu tiên sai | [portrait cases](../tests/integration/test_editorial_moments033.py) |
| Đại diện | Hai keep cũ trong clean set vẫn một giao; đổi đại diện/Undo đồng bộ peers và counters | [kiểm thử review evidence](../tests/ui/test_review_evidence_rc2.py), [representative UI](../tests/ui/test_v3_representative.py) |
| Reclass | Ngưỡng đổi từ raw metrics, manual không mất, source/model đổi không reuse | [raw metric reclassification](../tests/integration/test_raw_metric_reclassification.py), [reclassification evidence](../tests/integration/test_reclassification_evidence.py) |

### 12.4 Các điểm chưa được chứng minh

Không có precision/recall/false-reject rate trên một tập album khách độc lập đã chấm cho mắt, che khuất, posture, blur hoặc chọn đại diện trong hồ sơ chất lượng đã đọc. Các heuristic global blur và frame tilt tự mang nhãn unvalidated. Threshold DINO, semantic hair, moments và smile preference là policy hiện có, không phải ngưỡng đã chứng minh tối ưu cho mọi studio. RAW nhận đuôi không đảm bảo mọi mẫu camera. Gaze FRONT/CAMERA, người cùng track HIGH và confidence đường nghiêng là nhãn/độ đồng thuận của quy tắc cụ thể, không nên hiện như xác suất AI đúng.

Việc rebuild cần giữ đúng tensor, file hash và thứ tự gate trước khi hiệu chỉnh. Nếu muốn thay model/threshold, phải tạo version bằng chứng mới và đo trên các buổi chụp tách riêng dùng hiệu chỉnh/kiểm định, gồm mắt nhỏ tự nhiên, cười nheo, profile/cúi, tóc/tay che, nhóm nhiều người, cử chỉ khác, không người, RAW/JPG khác preview. Tài liệu này cung cấp hợp đồng hành vi hiện tại; các chứng cứ hiệu năng/EXE và kiểm kê tài sản thuộc tài liệu 05 và báo cáo build, không được suy ra từ một lần đọc mã.



## Bổ sung 24/12/2026 · Thuật toán nhánh V3

Bỏ retry Hand Landmarker trên ảnh gốc. Đo bàn tay từ preview với ngưỡng lưu lòng bàn tay ≥19 px. Trạng thái measured, unknown, outside, ambiguous. Chỉ xét outside khi cổ tay có bằng chứng nằm ngoài khung và cả vùng crop dự kiến cũng ngoài. Vùng tay được gán chồng trên nửa diện tích vùng nhỏ hơn thì bỏ gán, giữ bất định. Mức chồng này là giả thuyết thử nghiệm cần xác minh trên nhóm đông. Không suy tay sau lưng khi thiếu điểm. Bên còn lại có thể bảo vệ cử chỉ độc lập. Dùng ghép danh tính thay vì thứ tự detector. Chênh lệch shape >0,34 hoặc cả khuỷu và cổ tay dịch >0,60 theo đơn vị vai là điều kiện bảo vệ bổ sung, chưa hiệu chỉnh bằng album thật.

V9 bảo vệ khung hình tại bước moment và pose. Xếp hạng trước, giữ ảnh cố định rồi so với đại diện còn sống trong ±6 vị trí và ±10 giây khi có đủ giờ. pHash ≤40 hoặc DINO ≥0,97 chỉ chọn ứng viên. Yêu cầu so trực tiếp CONFIRMED và không có xung đột khách, hành động, khung hình. Đổi liên kết của ảnh phụ thuộc chỉ khi đã so được trực tiếp. Không tự bù chỗ trống bằng ảnh cùng dáng. Trên 30%, xét loạt nhiều ảnh trước và chỉ hạ ảnh phụ khi có đại diện tốt hơn đã xác minh. Dưới 25%, chỉ xét dự phòng do giới hạn dáng, không có cảnh báo, khác các đại diện trong loạt và qua rà trùng lân cận. Chế độ content bỏ bước tỷ lệ. Không đổi ngưỡng mắt, model, Table Coverage hoặc trần V10.
