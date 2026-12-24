# 02 — Giao diện và tương tác OTIS_CULLING

**Phạm vi:** OTIS_CULLING, bản phát hành đầu tiên, workflow 3. Số hiệu nội bộ `1.0.0` không hiển thị trên giao diện.  
**Mục tiêu:** đủ thông tin để dựng lại cửa sổ Qt, đường gọi hành động và trạng thái hiển thị mà không phải đoán từ screenshot hoặc HTML.  
**Cách đọc:** tên class/symbol là điểm tra cứu trong [mã nguồn](../src/otis_culling/); các liên kết kiểm thử là kiểm thử có sẵn. Tài liệu này không tuyên bố đã chạy lại tất cả UI test hoặc đã kiểm mọi DPI trên EXE.

Đọc [01 — Sản phẩm và chức năng](01_SAN_PHAM_VA_CHUC_NANG.md) trước khi nối hành động; đặc biệt các phần nguồn đang chọn/nguồn phiên, single_clean_pick, gu cá nhân và gate COPY. [03](03_KIEN_TRUC_SOURCE_VA_DU_LIEU.md), [04](04_MODELS_VA_THUAT_TOAN.md), [05](05_BUILD_KIEM_THU_VA_TAI_TAO.md) cung cấp cấu trúc dữ liệu, thuật toán và quy trình chạy xác minh.

## 1. Nguồn sự thật và danh sách thành phần cần dựng

Bản hiện tại là **PySide6 native**, không phải một WebView tải trang HTML. Điểm vào `app.main()` dùng Fusion và `MainWindow(workflow_version=3)`. MainWindow mặc định workflow 2 nếu gọi không tham số; nhiều test cũ dùng mặc định này. Khi tái tạo bản hiện tại hoặc chụp fixture phải truyền workflow 3 rõ ràng.

| Thành phần | File/symbol chuẩn | Trách nhiệm |
|---|---|---|
| Cửa sổ và nối nghiệp vụ | [app.py: MainWindow](../src/otis_culling/app.py) | Source, worker, run, model, review, history, settings, transfer |
| Khung màn chính | [otis_shell.py: build_shell](../src/otis_culling/desktop/otis_shell.py) | Header, sidebar, heading, sourcebar, toolbar, progress, gallery, footer |
| Thư mục/menu/gate | [otis_actions.py](../src/otis_culling/desktop/otis_actions.py) | Ghim, tìm thư mục, menu, lịch sử gần nhất, enable/disable hành động |
| Model và card | [photo_grid.py](../src/otis_culling/photo_grid.py) | Filter, order, selection, delegate paint và hit-test |
| Hàng ảnh giữ tỷ lệ | [otis_gallery_layout.py: GalleryRows](../src/otis_culling/desktop/otis_gallery_layout.py) | Kích thước cell theo tỷ lệ preview, reflow phần bị ảnh hưởng |
| Nhãn và giải thích | [issue_presentation.py](../src/otis_culling/desktop/issue_presentation.py), [review_filters.py](../src/otis_culling/desktop/review_filters.py) | Màu/thứ tự badge, nghĩa nhãn, primary reason, tag index |
| Xem lớn trong trang | [large_review.py: LargeReview](../src/otis_culling/desktop/large_review.py) | Một ảnh + thông tin, điều hướng, Giữ/Bỏ, chọn batch |
| Chi tiết nổi | [detail_dialog.py: PhotoDetailDialog](../src/otis_culling/desktop/detail_dialog.py), [detail_overlay.py](../src/otis_culling/desktop/detail_overlay.py) | Hai pane, zoom/pan, ROI, source verification, backdrop dismissal |
| So cảnh/nhóm cũ | [scene_review.py](../src/otis_culling/desktop/scene_review.py), [group_review.py](../src/otis_culling/desktop/group_review.py) | Hai đường review tùy dữ liệu burst_v3 |
| Tiến độ live | [live_lanes.py](../src/otis_culling/desktop/live_lanes.py), [otis_progress.py](../src/otis_culling/desktop/otis_progress.py) | Làn ảnh, strip, preview, overflow và count gần đây |
| Các hộp phụ | [profile_editor.py](../src/otis_culling/desktop/profile_editor.py), [general_settings.py](../src/otis_culling/desktop/general_settings.py), [history_dialog.py](../src/otis_culling/desktop/history_dialog.py), [transfer_dialog.py](../src/otis_culling/desktop/transfer_dialog.py) | Form, cấu hình, lịch sử và chuyển tệp |

**Asset thực:** icon ứng dụng ở [desktop/assets/otis.ico](../src/otis_culling/desktop/assets/otis.ico). Brand dùng QIcon này cho EXE/app/header. Icon thao tác là SVG path sinh trong `otis_shell._PATHS`, không phụ thuộc bộ ảnh PNG web. Các shape gồm folder, transfer, undo, redo, layers, sliders, refresh, gear, grid, image, list, check, close, pin, forward, back, play.

**Tài liệu lịch sử đã tham khảo:** hồ sơ UI cũ và bản mô phỏng giao diện bằng HTML (không còn trong repository). Bản HTML có ảnh giả lập, các scene mở bằng query string và controls mô phỏng. Nó hữu ích cho ngôn ngữ hình ảnh ban đầu; các số liệu 18 giữ/6 bỏ, nút COPY/MOVE, API/Album của HTML không chứng minh engine hoặc native có tính năng tương ứng. Xem các điểm khác ở mục 17.

## 2. Cửa sổ, bố cục và mật độ

MainWindow khởi tạo **1440×900 logical px**, tối thiểu **800×680**. Tiêu đề cửa sổ luôn là **OTIS_CULLING** (hằng `APP_NAME` trong `otis_culling/__init__.py`), không kèm số phiên bản. Phần client chia header ngang, sidebar trái và nội dung linh hoạt bên phải. Không thiết kế như trang web có breakpoint mobile.

| Vùng | Kích thước/căn chỉnh theo mã |
|---|---|
| Root | QVBoxLayout, margin 0, spacing 0 |
| Header | Cao cố định 46; margin trái 20, phải 18 |
| Brand | Icon 34×34; chữ “Culling”; accessible name OTIS_CULLING/OTIS |
| Sidebar | Margin 14,16,14,14; spacing 8; tree row cao 25, indentation 13 |
| Heading Lọc ảnh | Minimum height 49; spacing 5; tiêu đề 21px semibold |
| Sourcebar | Minimum height 36; spacing 6; ô path minimum width 75 |
| Toolbar | Margin 0,4,0,6; hai hàng; spacing 4 |
| Progress gọn | Margin 10,7,8,7; progress bar cao 6, không text bên trong |
| Batch bar | Margin 12,5,12,5; nằm dưới gallery |
| Footer | Margin 0,4,0,2; spacing 8; status có word-wrap |
| Nút chung | Minimum height 30; radius 5; padding 4px 9px |
| Nút icon-only | Rộng 30; icon 15×15 |
| Segments | Padding ngoài 2; spacing 1; minimum button height 25 |

CompactReviewLayout chỉnh margin nội dung thành **gutter,3,gutter,5**. Đây là giá trị sau cùng, thay cho margin ban đầu của build_shell.

| Bề rộng cửa sổ | Sidebar | Gutter | Hiển thị |
|---|---:|---:|---|
| Dưới 940 | 164 | 15 | Compact |
| 940–1179 | 206 | 15 | Compact |
| 1180–1389 | 222 | 17 | Đầy đủ nhãn |
| Từ 1390 | 242 | 22 | Đầy đủ nhãn |

Compact nghĩa ẩn slider cỡ thumbnail, đổi Lưới/Xem lớn/Danh sách/Nhóm trùng thành icon; accessible name và tooltip vẫn giữ. Nhãn đường dẫn RAW phụ chỉ hiện ở mode hai thư mục và bề rộng từ 1180; nút RAW vẫn cung cấp tooltip đường dẫn. Không tự áp dụng scale lên ROI hoặc tọa độ ảnh để đạt layout.

**Nguồn/kiểm thử:** [app.py: MainWindow.__init__](../src/otis_culling/app.py), [otis_shell.py](../src/otis_culling/desktop/otis_shell.py), [accessibility.py: CompactReviewLayout](../src/otis_culling/desktop/accessibility.py), [test_responsive_toolbar_geometry.py](../tests/ui/test_responsive_toolbar_geometry.py), [test_otis_gallery_layout.py](../tests/ui/test_otis_gallery_layout.py). Một số test shell đời cũ dùng workflow 2; chỉ dùng chúng cho phần layout chung.

## 3. Bảng màu, chữ và trạng thái điều khiển

### 3.1 Màn chính

Font chính là **Segoe UI**; QLabel/control phổ thông 12px. Wordmark 17px bold, title 21px semibold, sidebar heading 13px semibold, stats 11px. Card dùng QFont point size riêng ở mục 6; không coi mọi chữ là cùng hệ px.

| Token/vùng | Màu chuẩn |
|---|---|
| Root | #0b0d11 |
| Grid nền | #0a0b0f |
| Header | #16191f, viền dưới #2d323c |
| Sidebar/tree | #101318, viền #292e37, chữ #b9c1cd |
| Text chính | #e5e7eb |
| Muted/footer | #a6aebc |
| Stats | #929cab |
| Input | nền #1c2027, chữ #d6dce5, viền #343b46 |
| Path input | nền #101318, viền #252a33 |
| Nút thường | nền #20242c, chữ #d5dbe3, viền #343b47 |
| Nút hover | nền #2d333d, viền #505866 |
| Nút pressed | #171b22 |
| Primary | nền/viền #d7b66d, chữ #211a0d; hover #e7c886 |
| Segment checked | nền #30291b, viền #75603a, chữ #ecd39f |
| Nút cần duyệt | chữ #ecc38b; checked nền #40321e, viền #b28950 |
| Reject | chữ #f2a5aa, nền #352128, viền #66393f |
| Disabled | nền #1a1e24, chữ #79818e, viền #2e333c |
| Progress | card #1a1e25/viền #333a45; track #2b313a; chunk #d7b66d |
| Batch | nền #171b21, viền trên #494232 |
| Focus button trong BUTTON_STYLE | Viền 2px #e9cb8a; accessibility có thể bổ sung focus token |

SVG icon có viewBox 24×24, stroke-width 1.7, linecap/linejoin round; render pixmap 64×64, DPR 2. Nút primary dùng icon #211a0d; các action khác dùng #d7b66d. Muốn parity phải giữ icon cùng stroke và vị trí thay vì dùng emoji khác font.

### 3.2 Các lớp style riêng

Cài đặt lọc và transfer dùng `CULL_DIALOG_STYLE`: nền #15191f, body/scroll đồng màu; input #1d222a/viền #3b4350; title 18px; section 14px; footer #171b21; lỗi form #f4a5ad trên #352128. Slider track cao 4, handle rộng 14 với margin -5.

Cài đặt chung dùng nền #111114, card #19191d/viền #39373a/radius 9, chữ chính #e8e7e2; title 25px; heading 16px #ebd8a5. Không đổi toàn bộ ứng dụng sang style của GeneralSettingsDialog.

**ProfileEditor là một trường hợp riêng:** constructor nhận `controller.window` làm parent nhưng không gắn stylesheet tối. `ProfileController.edit()` chỉ tạo dialog rồi gọi exec; ROOT_STYLE gắn vào central QWidget của shell, không phải toàn bộ QApplication. Vì vậy form Gu lọc/Quyết định tự động trong môi trường Fusion đã chụp có nền sáng theo Qt palette. Đây là hành vi source hiện hành, khác SettingsDialog cổ điển có CULL_DIALOG_STYLE; không tự tô tối ProfileEditor rồi gọi đó là parity. Xem [profile_editor.py: edit, ProfileEditor.__init__](../src/otis_culling/desktop/profile_editor.py) và ảnh tại mục 16.1.

ThemeTokens còn định nghĩa dark (#0A0B0F/#E6E8EC/focus #55C5FF/accent #D4B26A), light và high-contrast. **Có token light không có nghĩa theme switch sáng hoạt động**: phần chọn màu trong Cài đặt chung bị disabled. High-contrast đọc thiết lập Windows và có đường áp dụng thật.

**Nguồn:** [otis_shell.py: ROOT_STYLE, BUTTON_STYLE, icon](../src/otis_culling/desktop/otis_shell.py), [transfer_dialog.py: CULL_DIALOG_STYLE](../src/otis_culling/desktop/transfer_dialog.py), [general_settings.py: STYLE](../src/otis_culling/desktop/general_settings.py), [theme.py](../src/otis_culling/desktop/theme.py).

## 4. Điều khiển màn chính và menu thực tế

### 4.1 Thứ tự trên màn hình

Header: brand bên trái, **Cài đặt chung** bên phải. Sidebar: Thư mục, tab Ghim/Chưa ghim, nút ghim, ô Lọc thư mục, cây hoặc kết quả, Đã lọc/Xem tất cả, card phiên gần nhất, khôi phục nếu có.

Heading nội dung: **Lọc ảnh** → khoảng trống → Hoàn tác → Làm lại → **Nhóm trùng** → **Nhóm cần ghép (N)** → **Cài đặt lọc** → **Phân tích hoặc Lọc lại** → **Chuyển ảnh đạt/lỗi · N**. Không vẽ cả Phân tích và Lọc lại như hai lệnh chạy đồng thời. Lọc lại hiện khi đã kết thúc và lựa chọn nguồn khớp phiên; nếu chuẩn bị nguồn khác, Phân tích hiện lại. Nút Kiểm tra lỗi tồn tại nhưng bị ẩn khỏi heading; người dùng truy cập qua menu.

Sourcebar: Quay lại icon, Duyệt thư mục, path input, count định dạng, nhãn RAW phụ, RAW…, mode. Sau khi có nguồn, Duyệt thư mục chỉ còn icon. Workflow 3 có thêm hàng status **Lọc tiêu chuẩn · Gu cá nhân tắt**, hoặc **Lọc theo gu · [tên] · [mode]**, và nút xem snapshot gu của phiên khi mở lịch sử.

### 4.2 Menu Cài đặt lọc

| Thứ tự/cụm | Nhãn và đường gọi |
|---|---|
| 1 | Phân tích lại → GalleryActions.analyze → start_analysis nếu gate cho phép |
| 2 | Mở thư mục đang lọc → QDesktopServices với nguồn của run |
| 3 | Thư mục JPG / RAW… → chooser theo mode hiện tại |
| 4 | Cài đặt lọc… → open_settings → ProfileController.classic_settings ở bản hiện tại |
| 5 | Kiểm tra lỗi… → open_errors |
| 6 | Lưu báo cáo lỗi → export_error_report |
| Separator + 7 | Trả ảnh đạt về chỗ cũ → recovery theo nguồn album |
| Gu cá nhân | Lọc theo gu cá nhân, checkable, persist opt-in |
| Khi opt-in bật | Combo gu/mode, Thiết lập gu…, Quyết định theo gu… |
| Scene | Ý nghĩa các nhãn…; Nhóm để ghép mặt… |
| Khi menu được chuẩn bị | Gu của studio… được thêm/hiện cho workflow 3, chỉ bật khi có phiên đã lưu |

Không giữ nguyên “70 action” của hồ sơ cũ rồi cho các action chưa nối chạy placeholder. Căn cứ xác định lệnh là connection trong GalleryActions, add_scene_actions và install_studio_action.

**Nguồn/kiểm thử:** [otis_actions.py: GalleryActions](../src/otis_culling/desktop/otis_actions.py), [studio_menu.py](../src/otis_culling/desktop/studio_menu.py), [studio_preferences.py: install_studio_action](../src/otis_culling/desktop/studio_preferences.py), [test_otis_actions.py](../tests/ui/test_otis_actions.py).

### 4.3 Sidebar nguồn

Cây QFileSystemModel chỉ hiện thư mục; mặc định root là home, theo nguồn được chọn kể cả ổ rời. Single-click được trì hoãn bằng QApplication.doubleClickInterval; double-click hủy lựa chọn đang pending và toggle mở nhánh. Enter chọn index hiện tại. Không đồng thời mở nhánh và tự phân tích vì double-click.

Tab Chưa ghim ẩn các thư mục đã ghim trong cây. Tìm kiếm không scan toàn ổ; nó dùng nguồn hiện tại, nguồn từ catalog và thư mục đã nạp trong những nhánh mở. Kết quả có tên ngắn, tooltip full path, icon folder của Qt, row cao 28. Ghim lưu SQLite, chuẩn hóa path bằng normcase. Nếu lưu ghim thất bại phải báo lỗi, không giả đã ghim.

Card lịch sử mới nhất có tên, tổng/đạt/lỗi/cần duyệt. Chỉ dùng thumbnail đã xác minh của phiên đang active, tối đa bốn hình; không giải mã ảnh bất kỳ lúc khởi động chỉ để trang trí card. Strip 156×32, mỗi crop 38×32 cách 1px; card cao tối thiểu 100 khi có hình, 64 khi không có.

## 5. Tab kết quả, dấu hiệu và count

Các tab visible bản hiện tại sau refresh: **Đạt N**, **Duyệt N**, **Lỗi N**. Nút Tất cả được tạo nhưng hidden. Default sau kết thúc là KEEP nếu có, sau đó REVIEW nếu KEEP rỗng, rồi REJECT. Trước kết quả, model vẫn có trạng thái ALL nội bộ.

Hàng dấu hiệu gồm nhãn **Dấu hiệu**, các chip Mọi ảnh, Mờ / rung, Mắt, Trùng, Cùng khoảnh khắc và combo **Thêm bộ lọc…**. Hàng này chỉ hiện khi model có ảnh và workflow 3 không còn ALL. Combo tối đa rộng 310; accessible name “Lọc theo lý do chính hoặc từng dấu hiệu”. Hàng thứ nhất bên phải có slider 130–420, mặc định 194, rộng 70, rồi Lưới/Xem lớn/Danh sách.

| Tab | Quick tag thêm |
|---|---|
| KEEP | Biến thể khác; Bạn đã giữ |
| REVIEW | Mắt chưa rõ; Hai ảnh tương tự cần so |
| REJECT | Trùng đã xác nhận; Bạn đã bỏ |

Chip có text “nhãn N”, accessible name đầy đủ. Quick chip có thể elide nhãn theo ngân sách 126px nhưng tooltip giữ đủ. Combo có hai heading disabled: “Lý do chính · mỗi ảnh một lý do” và “Dấu hiệu · một ảnh có thể có nhiều”. Entries tạo trước theo LABELS, sort theo nhãn. Không xóa/repopulate combo mỗi lần click tab: QPersistentModelIndex của một tag phải còn hiệu lực. Unknown codes của catalog được thêm qua extra_keys.

Filter kết quả và filter dấu hiệu là AND. Mờ / rung bao gồm BLUR và BLUR_SUSPECTED_GLOBAL; Mắt bao gồm EYES_CLOSED, HEAD_DOWN_EYE, EYE_UNCERTAIN. Trùng có thể nhận cả set v3; không chỉ ảnh chứa literal DUPLICATE. Count của chip tính trong tab hiện hành. Một ảnh có hai dấu hiệu đóng góp 1 vào mỗi dấu hiệu nhưng 1 vào tab.

OPEN_EYES, SHARP_SUBJECT và REPRESENTATIVE bị ẩn khỏi dấu hiệu gallery. Primary reason REPRESENTATIVE vẫn xuất hiện dưới tên “Chọn từ nhóm trùng”. Các bằng chứng này có thể hiện ở chi tiết; không xóa dữ liệu chỉ vì UI gallery ẩn.

`ReviewFilterIndex` lưu đóng góp cũ theo asset để trừ trước khi cộng mới, tránh tăng đôi count khi cùng object bị sửa in-place. Trong category tab strict, không thêm peer ngoài tab vào gallery. Nếu một đường ALL/legacy có context, phải có nhãn “Ảnh đối chiếu” và “+ N ảnh đối chiếu” riêng; không cộng vào tab.

**Nguồn/kiểm thử:** [review_filters.py: ReviewFilterIndex](../src/otis_culling/desktop/review_filters.py), [otis_shell.py: GalleryFilterControls](../src/otis_culling/desktop/otis_shell.py), [test_review_evidence_rc2.py: test_preloaded_tags_keep_their_rows_and_count_edits_once](../tests/ui/test_review_evidence_rc2.py), [test_issue_chip_counts.py](../tests/ui/test_issue_chip_counts.py).

## 6. Hợp đồng card ảnh: hình, nhãn, màu và vùng bấm

### 6.1 Virtual grid và hình học

PhotoGrid là QListView với một PhotoListModel và một PhotoCardDelegate; không tạo một QWidget đầy đủ cho mỗi ảnh. GRID dùng IconMode, LeftToRight, wrapping, movement Static, resize Adjust, uniformItemSizes=False, spacing 0. Thumbnail cache của delegate giới hạn 24 MiB và 512 entries, key gồm asset_id, trạng thái dim và hash bytes.

Hằng mặc định delegate: CARD_W=194, CARD_H=231, IMAGE_HEIGHT=183. GRID hiện tại không ép mọi cell đúng 194×231: GalleryRows căn hàng dựa tỷ lệ preview đã quay đúng hướng. HORIZONTAL_INSET=18, VERTICAL_INSET=50, MIN_IMAGE_WIDTH=96. Tỷ lệ lấy từ IHDR PNG nếu có, fallback kích thước asset. Tỷ lệ dùng cho layout clamp tối đa 5 và tối thiểu theo width mục tiêu; khi vẽ ảnh vẫn giữ đúng tỷ lệ thực. Hàng cuối không phóng quá target; hàng khác giới hạn khoảng 1,25×target và tăng khi badge cần thêm chỗ.

Delegate giữ vùng ảnh, status và caption riêng. Bounds cell inset 3; vùng ảnh thêm 6 mỗi bên. Status height = font metrics của Segoe UI 8pt bold +6. Filename dùng Segoe UI 9pt, elide giữa; quan hệ dùng 8pt, elide phải. Không cắt luôn ảnh dọc thành khung ngang; vẽ KeepAspectRatio trong vùng đã tính.

### 6.2 Vùng thao tác GRID

Các hitbox lấy cùng `card_action_rects` với painter. Gọi inner là image_rect:

| Hành động | Vùng tương đối với inner | Hành vi |
|---|---|---|
| Vòng chọn | x+5,y+5,23×23 | Toggle batch selection; không đổi keep |
| Phóng ảnh | right−27,y+5,23×23 | Mở PhotoDetailDialog |
| Giữ/Bỏ | x+5,y+35,67×27 | Nếu effective keep thì đề nghị Bỏ; còn lại đề nghị Giữ |
| Ô group kỹ thuật | x+35,y+5,rộng min(96,max(1,w−70)),cao20 | Dùng tùy loại nhóm; nhóm v3 chủ yếu có caption quan hệ riêng |
| Caption quan hệ | bounds.left+8,bounds.bottom−18,width−16,cao17 | Mở nhóm/cảnh của đúng asset |
| Badge | Chính vùng đã layout/vẽ | Gửi mã issue + asset; chỉ mở evidence nếu mã thuộc decision.issues |

Giữ/Bỏ, vòng chọn và phóng xuất hiện khi hover **hoặc keyboard focus**. Focus không được chỉ mô phỏng bằng hover chuột. Khi press/release ở hai asset hoặc hai vùng khác nhau, không thực thi lệnh. Vòng chọn đổi tại press; các hành động còn lại xác nhận target tại release.

Không cam kết mọi tag dẫn xuất đều bấm mở được bằng chứng: `open_issue_evidence` kiểm mã có trong `decision.issues`. Tag như MANUAL_KEEP có thể được vẽ từ tags nhưng không thuộc tập lỗi; cần giữ đúng boundary này hoặc thiết kế thay đổi riêng nếu muốn cải tiến.

### 6.3 Ảnh bỏ và các loại viền

Ảnh effective reject đi qua `original_removed_image`:

1. Chuyển bản sao sang RGB32.
2. Trộn grayscale với trọng số **1 − 0,5/(1−0,35) = 0,230769…**.
3. Phủ màu nền theme với alpha **0,35**.
4. **Riêng GRID hiện tại** phủ thêm đen RGBA(0,0,0,92) lên target ảnh đã vẽ.

Điểm 4 là khác biệt thực trong painter hiện tại so với mô tả cũ chỉ có 35%. LIST không có lớp đen bổ sung này. LargeReview dùng cùng phép gray+overlay nhưng nền #171a20; detail dùng ảnh để kiểm tra, không được tùy tiện lấy thumbnail đã dim làm bằng chứng chất lượng.

KEEP không dim. PENDING chưa có quyết định không tự phủ lớp đen 20% theo bản nháp lịch sử. Nguồn ảnh và QImage gốc không được sửa bởi painter.

Viền ngoài theo `source_border_kind`, **không theo màu badge ưu tiên**:

| Ưu tiên | Điều kiện | Màu |
|---:|---|---|
| 1 | Giữ tay có hiệu lực hiển thị | #2cc692 |
| 2 | Cần duyệt, hoặc HEAD_DOWN_EYE chưa có override | #e39f4c |
| 3 | Tab REJECT + issue DUPLICATE, máy chọn và không lỗi gốc xác định | #2cc692 |
| 4 | Effective reject | #526070 |
| 5 | Chỉ hover, không có border type | #3c414c |

Viền trạng thái 2px ở bounds inset1, radius8. Selection là vòng **#f0d79d**, 2px inset3/radius7. Keyboard focus là **#55C5FF**, 2px inset5/radius7; high contrast dùng #FFD740. Cả hai dùng NoBrush, không tô lớp phủ lên ảnh. Selection không phải “Giữ”; focus không phải selection.

**Nguồn/kiểm thử:** [ui.py](../src/otis_culling/ui.py), [photo_grid.py: paint, card_action_rects](../src/otis_culling/photo_grid.py), [test_source_border_real_painter.py](../tests/ui/test_source_border_real_painter.py), [test_keyboard_focus_ring_distinct.py](../tests/ui/test_keyboard_focus_ring_distinct.py), [test_photo_card_selection_focus_contract.py](../tests/ui/test_photo_card_selection_focus_contract.py).

### 6.4 Thứ tự màu dấu hiệu và ROI

Ưu tiên yêu cầu **Trùng > Mờ/Rung > Nhắm mắt > Cúi xuống** được thể hiện trong `ISSUE_ORDER`, với các mức nghi mờ/mắt chưa rõ chen ở vị trí riêng. Mọi badge vẫn được giữ; ưu tiên chỉ chọn thứ tự hoặc màu chủ đạo khi cần.

| Mã | Nhãn đầy đủ / compact | Màu |
|---|---|---|
| DUPLICATE | Trùng | #F2C94C |
| BLUR | Mờ / rung / Mờ/rung | #F28A4B |
| BLUR_SUSPECTED_GLOBAL | Nghi mờ toàn ảnh (duyệt lại) / Nghi mờ | #EDB75A |
| EYES_CLOSED | Nhắm mắt | #EF5350 |
| HEAD_DOWN_EYE | Cúi xuống / Cúi đầu | #A47AF4 |
| EYE_UNCERTAIN | Mắt chưa rõ | #D99758 |
| TILT_WARNING | Ảnh nghiêng / Nghiêng | #D9A65C |
| DARK_IMAGE | Ảnh tối | #66A6DF |
| UNREADABLE | Không đọc được / Lỗi đọc | #9C9C9C |
| RAW_UNSUPPORTED | RAW không hỗ trợ / Lỗi RAW | #8B919B |
| SAME_MOMENT | Cùng khoảnh khắc | #D7BA70 |
| FACE_CHECK_UNAVAILABLE | Chưa kiểm tra được mặt và mắt / Chưa đo mặt/mắt | #D99758 |
| Mã positive chưa có màu riêng | Nhãn từ LABELS | #82D2AC |
| Mã còn lại chưa có màu riêng | Nhãn từ LABELS hoặc mã | #8B919B |

SAME_MOMENT có màu riêng nhưng không nằm đầu ISSUE_ORDER như DUPLICATE; những mã không trong order được xếp sau, theo code. FACE_NOT_VISIBLE, FACE_REGION_UNCERTAIN, AWAY_FROM_CAMERA, POSSIBLE_OUTSIDER, PAIR_CONFLICT có nhãn compact tương ứng Khuất mặt, Vùng mặt, Hướng nhìn, Ngoài nhóm?, Xung đột ghép.

Badge dùng Segoe UI 8pt, nền RGBA(25,29,35,230), radius4. Nếu đủ chiều cao và rộng, mỗi lỗi là một hàng 18px, bước 19. Nếu chật, dùng compact_label, wrap hàng theo font metrics; không bỏ bớt lỗi hoặc dùng một dấu “+” thay cho dữ liệu quan trọng. Geometry badge dùng chung cho paint, help và hit-test.

ROI trên card chỉ lấy BLUR/EYES_CLOSED/HEAD_DOWN_EYE/EYE_UNCERTAIN và face_regions hợp lệ. Chuẩn hóa x,y,w,h phải hữu hạn, trong [0,1], width/height dương, toàn box nằm trong ảnh. Box được chiếu theo **target thật đã letterbox**, không theo cả cell. Màu ROI là issue đầu tiên của tập face issues; DUPLICATE không tạo vùng mặt giả.

### 6.5 Caption và tooltip

Status dưới ảnh là Cần duyệt, Bạn đã giữ, Bạn đã bỏ, Bỏ hoặc Máy chọn #N/Nhóm #N tùy trạng thái. Quan hệ v3 có caption riêng như “Chọn từ nhóm [tên] · N ảnh” ở đại diện, hoặc “Đã giữ [tệp đại diện]” ở ảnh dư. Không đổi nhãn giữ tay chỉ dựa trên raw override; dùng visible_override để xử lý single_clean_pick.

**Giới hạn bản hiện tại cần ghi đúng:** PhotoCardDelegate.helpEvent nhận QEvent.ToolTip và trả True; PhotoListModel.data không trả ToolTipRole. Do đó không mô tả tooltip filename của card gallery là chức năng đang có, dù PRD/README cũ yêu cầu nó. Filename caption vẫn có. Tooltip ở live strips, path, menu, source/history là những controls riêng.

**Kiểm thử liên quan:** [test_compact_issue_badges.py](../tests/ui/test_compact_issue_badges.py), [test_032_issue_guide.py](../tests/ui/test_032_issue_guide.py), [test_issue_badge_click_action.py](../tests/ui/test_issue_badge_click_action.py).

## 7. Danh sách và Xem lớn là hai trải nghiệm riêng

### 7.1 Danh sách

LIST dùng QListView ListMode, TopToBottom, không wrap, spacing4, uniformItemSizes=True. Card base720×70 nhưng sizeHint lấy viewport width và tăng row height để chứa các badge. Thumbnail42×52. Vùng ngang chia tên/nhóm, badge, quyết định/CTA và vòng chọn 22×22 ở phải. Tên/nhóm được elide giữa; màu decision Giữ #82d2ac, Cần duyệt #f4c27d, còn lại #acb5c2.

Vòng batch selection luôn được vẽ ở LIST. Khi chưa hover, phần dưới status có provenance “Bạn đã giữ” hoặc “Máy chọn #N” nếu phù hợp; khi hover/focus chuyển sang CTA. Không chồng status, dấu hiệu và nút lên cùng một cột hẹp.

### 7.2 Xem lớn trong trang

LARGE không chỉ phóng cell grid. `LargeReview` được đặt trong gallery stack; grid bị ẩn và trang một ảnh hiện. Canvas bên trái, sidebar thông tin cố định **226px** bên phải, khoảng cách 14; không phải PhotoDetailDialog.

Canvas có X đóng về mode trước đó; ảnh fit KeepAspectRatio trong content inset8; footer có vị trí n/tổng, trước, Giữ, Bỏ, sau. Sidebar gồm filename, badges, TRẠNG THÁI DUYỆT (Quyết định/Nhóm ảnh/Xếp hạng), THÔNG TIN ẢNH (Định dạng/Kích thước hoặc Khung phân tích/Chiều ảnh), ĐƯỜNG DẪN và Chọn ảnh này/Xem chi tiết/Mở thư mục chứa ảnh.

Trước/sau **quay vòng** trong tập filter. PhotoDetailDialog ở mục 8 thì không quay vòng. Mode LARGE lưu active_asset_id; nếu filter rỗng giữ anchor nếu ảnh vẫn thuộc model, nếu source reset thì bỏ anchor. Escape quay lại GRID/LIST trước đó, focus về grid. Giữ/Bỏ cập nhật kết quả và có thể làm ảnh rời filter; không tự đánh dấu batch. Xem chi tiết mở overlay với show_details=True.

Ảnh stale không hiện thumbnail cũ, thay bằng yêu cầu phân tích lại. Khi nguồn lịch sử chưa hydrate, hiện “Chưa có ảnh xem trước đã xác minh.” Nút Giữ/Bỏ chỉ bật cho OK/PENDING.

**Nguồn/kiểm thử:** [large_review.py](../src/otis_culling/desktop/large_review.py), [test_otis_large_review.py](../tests/ui/test_otis_large_review.py), [test_otis_list_review.py](../tests/ui/test_otis_list_review.py), [test_results_three_view_modes.py](../tests/ui/test_results_three_view_modes.py).

## 8. Overlay chi tiết và so hai ảnh

### 8.1 Bố cục

Khi có parent, DetailOverlay là cửa sổ frameless/translucent WindowModal phủ đúng workspace. Backdrop RGBA(8,10,14,158). Panel tối đa gần **1100×760**, width=min(1100,78% workspace), height=min(760,86% workspace); margin hai chiều ít nhất 12. Overlay theo move/resize của workspace. Khi không có parent, dialog resize 1100×760, min 680×520.

Panel #111318, chữ #e5eaf0, radius7. Toolbar theo thứ tự: **← Ảnh trước**, **Ảnh sau →**, **Vừa khung**, **100%**, **−**, **+**, tỷ lệ %, khoảng trống, X. X32×30, accessible “Đóng ảnh”, tooltip Esc.

Hai cột cùng stretch1: caption rồi QScrollArea căn giữa chứa QLabel ảnh. Trái “Ảnh đang xem · [tên]”, phải “Ảnh đối chiếu · [tên]”. Bên dưới: **So hai ảnh** checkable mặc định checked, **Xem chi tiết/Ẩn chi tiết**, quan hệ “Xem nhóm trùng” hoặc “So cảnh · …” hoặc “So ảnh cùng cảnh”.

Evidence area cuộn, maximum height 170; nền #171a20. Nó chứa tóm tắt 16px semibold, metadata, notice thiếu vùng, crop 196×112, selector vùng nếu nhiều, dòng giải thích và Người và góc máy. Mặc định thu gọn; bật khi show_details hoặc focus_issue được cung cấp.

Footer ghi tên ảnh đích và hai nút màu Giữ/Bỏ. Khi peer pane hiện, nhãn **Giữ ảnh bên trái / Bỏ ảnh bên trái**; accessible name và tooltip thêm tên tệp. Giữ: nền #174632/viền #48b982; Bỏ: #49232a/#dc737d; focus trắng 2px.

### 8.2 Dữ liệu và điều hướng

Ảnh hiện hành và peer dùng hai khóa/generation riêng. Peer không lấy theo row+1. `comparison_record` ưu tiên đại diện thật và những liên kết chủ thể/ghép mặt trước peer chung. Peer có thể nằm ngoài filter, được lookup từ model đầy đủ.

Mở từ gallery ưu tiên danh sách visible; mở từ làn live với asset bị filter ẩn có thể dùng toàn model. Thứ tự điều hướng lại qua review_order. Arrow trước/sau bị disable ở hai đầu; không wrap. Mỗi lần chuyển ảnh reset current_zoom về 1; chế độ fit/100% giữ theo state hiện có. Khi model reset, active ID được giữ nếu còn; có thể thêm lại ảnh anchor vừa rời filter để viewer không áp dụng thao tác cho hàng mới. Nếu asset biến mất khỏi model, đóng overlay.

Bấm nút review lưu ID ở pressed; clicked dùng ID đó. Đừng đọc lại current row tại clicked nếu trong khoảng chờ đã có worker/model update. Khi callback hoàn tất, viewer cập nhật decision/badge/explanation; giữ pixel nếu source identity không đổi để không giải mã lại mỗi lần Giữ/Bỏ.

### 8.3 Zoom và pan

| Tác vụ | Hợp đồng |
|---|---|
| Vừa khung | fit=True, current_zoom=1; scale theo maximumViewportSize, giữ tỷ lệ |
| 100% | fit=False, current_zoom=1; 100% preview đã decode |
| + | Nhân 1,25, làm tròn 3 chữ số, clamp tối đa 4 |
| − | Chia 1,25, làm tròn 3 chữ số, clamp tối thiểu 0,25 |
| Ctrl + lăn chuột trên ảnh | Gọi zoom_in/zoom_out; lăn thông thường để scroll |
| Kéo chuột trái trên ảnh | Pan scrollbar của đúng pane theo delta global pointer |
| Resize viewport khi fit | Timer0 re-render để fit lại |
| Nhãn % | Tỷ lệ rendered width/preview width thực, không chỉ current_zoom×100 |

Hai pane dùng chung current_zoom và mode nhưng mỗi pane fit riêng theo viewport/kích thước ảnh, và pan riêng. Decode JPEG giới hạn 1600px; RAW sử dụng preview có sẵn. Bounded PNG từ cache phải ≤8MiB và cạnh lớn nhất ≤1600 trước khi cấp pixel. Không gọi 100% là xem pixel gốc RAW đầy đủ.

### 8.4 ROI, crop và trạng thái lỗi

Nguồn được kiểm trong QThread `photoSourceVerification`; khi đang đọc hiện “Đang xác minh tệp nguồn…”. Stale hoặc thiếu fingerprint theo yêu cầu: bỏ frame/crop, báo “Tệp nguồn đã thay đổi hoặc chưa có dấu vân tay xác minh.” Peer stale cũng không fallback sang thumbnail cũ.

Nếu code BLUR/EYES_CLOSED có policy_result.subject_regions, chỉ dùng box của người đã gây quyết định. Với mắt, lấy eye_regions của face VALID và đúng subject_ids; nhãn Mắt trái/phải thuộc phía người trong ảnh. Nếu không có subject_regions kiểu mới, chỉ dùng face_regions đã đo và hợp lệ. Nhãn cảnh như khuất mặt/vật che/người ngoài nhóm dùng measured_review_regions với vị trí lưu; không tự khoanh một mặt không có bằng chứng.

ROI chỉ được vẽ lên ảnh khi evidence mở; border3px màu issue đầu tiên của tập liên quan. Crop lấy từ frame chưa annotate, intersect biên ảnh, scale KeepAspectRatio vào 196×112. Có nhiều vùng thì selector hiện; một vùng thì ẩn selector; không có tọa độ cho lỗi cần vùng thì hiện notice cụ thể.

### 8.5 Đóng không gây click xuyên

X, Escape hoặc click vùng nền trống đóng overlay. Click/kéo trên ảnh là pan, controls/scrollbar không được coi là nền trống. _DismissSequence nuốt cả chuỗi press/release/double-click liên quan khi overlay biến mất trên Windows; nếu chỉ ẩn dialog tại mouse-down, mouse-up có thể kích hoạt ảnh phía sau.

Đóng từ backdrop có thể ẩn ngay trong khi worker xác minh đang ngắt; object phải được giữ tới worker finished. Đóng thông thường đợi worker dừng trước reject. Sau đóng phục hồi focus của control gọi, current index và vị trí scrollbar nếu control/asset còn hợp lệ. Live strip tái dùng nút nên tìm lại asset ID, không focus nhầm một ảnh khác đang chiếm nút.

**Nguồn/kiểm thử:** [detail_dialog.py](../src/otis_culling/desktop/detail_dialog.py), [detail_overlay.py](../src/otis_culling/desktop/detail_overlay.py), [photo_actions.py](../src/otis_culling/desktop/photo_actions.py), [test_detail_compare033.py](../tests/ui/test_detail_compare033.py), [test_detail_outside_click.py](../tests/ui/test_detail_outside_click.py), [test_otis_detail_shutdown.py](../tests/ui/test_otis_detail_shutdown.py).

## 9. Tiến độ và các làn ảnh trực tiếp

Màn tiến độ thay gallery và toolbar kết quả; batch bị ẩn. Ngoài progress bar gọn, LiveLanePanel là bố cục hai cột spacing16, margin2,4,2,4. Card trái tối đa 260px; phần phải là scroll surface với preview và strip.

Trái: tiêu đề 17px, ba hàng **Quét thư mục / Chấm ảnh / Dựng kết quả**, mục Ảnh gần đây, lane buttons **Tất cả / Mờ / rung / Nhắm mắt / Gần giống**, QListWidget ảnh đang phân tích, empty note và Xem thêm ảnh nhóm +N. Phải: current preview100×110 và tên, rồi strip mờ, mắt, gần giống. Chấm màu 8×8; strip scroll cao92, empty cao62.

Mỗi ProgressStrip có tối đa 8 ảnh gần nhất; nút ảnh 64×74, icon60×70, spacing6; nút thêm 48×74. Group-size badge đặt góc dưới phải. Hover ảnh update preview; click mở chi tiết; Enter trên list có thể activate. Nút +N chuyển sang lane tương ứng, focus list để duyệt phần còn lại.

LiveLanePanel giữ tối đa 512 record gần đây, mặc định tối đa 4 ảnh mỗi group trước overflow. Vì vậy count lane là count trên bộ đệm live, không thay count tổng worker. Lane DUPLICATE đếm nhóm và có phụ số ảnh; blur nhận cả global suspected. Tập recent và ảnh thumbnail phải gắn run_id+generation; kết quả cũ bị bỏ.

Duyệt ngay bật khi có dữ liệu phù hợp. Tạm dừng/Tiếp tục/Dừng chỉ hiện theo enabled state; không để ba nút cùng gợi ý trạng thái trái ngược. Khi lưu kết quả cuối thành công, live ẩn và gallery final hiện; không coi “Dựng kết quả” là đã commit DB.

**Nguồn/kiểm thử:** [live_lanes.py](../src/otis_culling/desktop/live_lanes.py), [otis_progress.py](../src/otis_culling/desktop/otis_progress.py), [app.py: _review_now, _render_live_updates](../src/otis_culling/app.py), [test_live_lanes_full_interaction.py](../tests/ui/test_live_lanes_full_interaction.py), [test_otis_progress.py](../tests/ui/test_otis_progress.py).

## 10. So cảnh, nhóm trùng và các công cụ chủ thể

### 10.1 SceneReviewDialog v3

Resize 940×690. Trên cùng chọn nhóm/cảnh, summary; dưới chia list trái minimum width 240 và vùng compare stretch2. Compare có combo ảnh đối chiếu, người, vùng và **Xem crop từ file gốc**. Vùng gồm Toàn ảnh, Thân, Mặt, Tay trái, Tay phải. Hai ảnh có caption chỉ rõ đang chọn/đối chiếu, min 120×160; preview hiển thị trong 270×330. Crop worker từ nguồn có thể tạo ảnh tới 580×480 trước khi fit.

Footer: **Chọn tấm này**, **Giữ ảnh bên trái/Bỏ ảnh bên trái** khi so, Hoàn tác, Làm lại, Đóng. Chọn tấm này chỉ cho set đã có đại diện/thành viên đủ điều kiện; ẩn khi single_clean_pick; chặn khi thiếu deliverable source. Nếu ngoại lệ nhiều giữ, tooltip giải thích sẽ thay các lựa chọn bằng một đại diện và có thể hoàn tác.

Picker có entry toàn cảnh tên đầu–tên cuối/N ảnh/N bộ, và entry riêng mỗi set “Nhóm [tên] · N ảnh”. Timer600ms cập nhật nhóm khi live thêm thành viên hoặc đổi quan hệ; phải giữ current ID và scroll. Chưa định vị vùng đối ứng thì ghi rõ, không dùng crop của người khác.

### 10.2 GroupReviewDialog cho dữ liệu cũ

Nếu record chưa có burst_v3, mở dialog760×530: nhãn group, summary, kiểu PERCENT/COUNT, spin%10–100 bước 10, spinN1–10, Áp dụng hạn mức, validation, list thumbnail112×84, Giữ đã chọn/Bỏ đã chọn/Undo/Redo/Đóng. Danh sách sort machine_rank rồi asset_id, show Laplacian đã đo hoặc chưa có. Không dùng màn này để suy chính sách representative bản hiện tại v3.

### 10.3 Người và góc máy

SceneSubjectDialog chứa ý đồ cảnh, độ nghiêng đo được theo độ và %, “Chấp nhận góc này cho cả cảnh”, người trong ảnh, vai trò trong loạt, ghi nhận tại ảnh, note và hai preview340×235. Các ghi nhận: tóc ngang trán, tóc che mắt trái/phải, tay che mặt, bó hoa che có chủ ý, vật tiền cảnh. Nút **Áp dụng cho cảnh/Đóng**; lỗi commit hiện ngay trong dialog. Chỉ áp dụng khi phiên/scene đã chốt, source chưa stale, revision còn đúng.

Độ nghiêng% là 100×tan(abs(angle)); slider0–100 ánh xạ atan(percent/100), không phải coi “10%” là “10°”. EyeThreshold dùng EAR4–35 chia 100; preview debounce100ms, báo số ảnh đổi nhãn tổng thể và số mặt đổi nhãn, crop mắt đã lưu nếu có.

**Nguồn/kiểm thử:** [scene_review.py](../src/otis_culling/desktop/scene_review.py), [group_review.py](../src/otis_culling/desktop/group_review.py), [subject_controls.py](../src/otis_culling/desktop/subject_controls.py), [test_v3_subject_controls.py](../tests/ui/test_v3_subject_controls.py), [test_group_evidence_and_percent_quota.py](../tests/ui/test_group_evidence_and_percent_quota.py).

## 11. Ghép mặt và gu studio

MergeDialog resize 820×630. Có chọn scene, matrix ảnh×người với trạng thái mắt, note, combo cặp mặt trong plan, bốn combo **Ảnh nền / Mặt cần thay / Ảnh cho mặt / Mặt lấy từ ảnh cho**, hai crop cao85, và **Ghim cặp mặt này / Gỡ danh sách ghép / Hoàn tác ghép / Xuất cho retouch… / Đóng**. Caption frame có relative path, media type và tên root để tránh nhầm tệp cùng tên.

Heading Nhóm cần ghép (N) dùng active_groups toàn bộ model, chỉ đếm plan có base/assignment dùng được. Khi N=0, hộp gợi chọn base/donor và “So hai ảnh bằng tay”; cần ít nhất hai ảnh OK, chưa khóa Bỏ và có vùng mặt. Xuất ghi ZIP qua file picker; không làm giả hình ghép thành phẩm.

PreferencesDialog v3 đổi tiêu đề thành **Gu của studio**, resize 740×640 và gắn StudioPanel. Đặt tên Buổi chụp, Lưu tên buổi. Ba tab: Có thể giữ; So cặp và xếp hạng; Sửa nhãn mắt. Có thể giữ có list và Xem ảnh/Xác nhận Giữ/Xác nhận Bỏ. So cặp có cảnh/thể loại, báo tiến độ dữ liệu kiểm định, ranking gợi ý, hai selector và nút Ưa ảnh trái/phải, lý do và Hoàn tác chọn cặp. Các thao tác review chỉ bật khi đây là run active của editor. Khi học gu tắt cho phiên, panel bị disabled với lý do.

**Quên hồ sơ gu trên máy** hỏi xác nhận mặc định No, khác Undo review hoặc Hoàn tác chọn cặp. Không gộp các loại Undo vào cùng một nút.

**Nguồn:** [desktop/merge_review.py](../src/otis_culling/desktop/merge_review.py), [preferences_dialog.py](../src/otis_culling/desktop/preferences_dialog.py), [studio_preferences.py](../src/otis_culling/desktop/studio_preferences.py), [pitch_corrections.py](../src/otis_culling/desktop/pitch_corrections.py).

## 12. Các hộp cài đặt và thời điểm lưu

### 12.1 Form Cài đặt lọc cổ điển

Resize 780×700, min width 590; title giữa; body cuộn; footer cố định. Body margin26,18,26,20; grid horizontal gap18, vertical13; cột label min 150.

| Nhóm | Trường và giới hạn |
|---|---|
| Ảnh lỗi | Mờ/rung, Nhắm mắt slider0–100; preset0 Tắt/33 Nhẹ/67 Vừa/100 Mạnh |
| Ảnh trùng | Slider0–100; preset0/25/50/75/100: Tắt/Nhẹ/Vừa/Mạnh/Rất mạnh |
| Mắt v3 | EAR tối thiểu 0,04–0,35 qua slider4–35; preview thay đổi nhãn |
| Góc cúi xuống | Pill mặc định 12°; không phải một slider điều khiển |
| Quota | Radio Theo số ảnh 1–10 hoặc Theo phần trăm 10–100, bước 10; phần trăm không chia hết 10 báo lỗi |
| Góc nghiêng | Switch, độ 0–90 bước 0,5, một số thập phân; UI% qua TiltTolerance |
| Tối | Cảnh báo quá tối switch |
| Output | Ảnh đạt sang thư mục mới/Ảnh lỗi ra riêng; COPY/MOVE; đây chỉ là lựa chọn, gate transfer vẫn có |
| Mẫu tên | Hai template theo target, token +Tên gốc/+Ngày, preview path |
| Đích | Đường dẫn đầy đủ hoặc trống để cùng cấp nguồn; Chọn…/Bỏ |
| Khác | Bao gồm thư mục con; Lưu thống kê lựa chọn thủ công |

Switch34×22, track31×17; knob11×11. Footer Về mặc định/Hủy/Xong. Trong đường hiện tại, ProfileController.classic_settings đổi Xong thành **Lưu cho lần quét sau**. Hủy/X/Escape không commit draft. Reset chỉ fill draft từ CullingSettings; chưa lưu nếu chưa chấp nhận.

Template phải chứa {tên gốc}, có thể chứa {ngày}, không có token lạ/path traversal/tên reserved/ký tự Windows cấm; ngày dùng UTC+7 định dạng dd.MM.yyyy. Invalid draft vô hiệu done và hiện lỗi; đừng chỉ validate khi đã ghi file.

### 12.2 ProfileEditor

Resize 900×690, title “Cài đặt lọc · Gu lọc và quyết định tự động”. Trên: combo gu/mode và Tạo từ mặc định/Nhân bản/Đổi tên/Xóa. Hai tab **Gu lọc · Ngưỡng đo** và **Quyết định tự động**. Tab rule có Bật/Điều kiện/Ngưỡng-căn cứ/Khi đủ/Khi thiếu. Không phải rule nào cũng được chọn reject: các hành động allowed lấy từ REJECTABLE và mã set/moment; FACE_CHECK_UNAVAILABLE có technical.

Thông số gồm EAR0,04–0,35; sensitivity 0–100; góc 0–90; dark_fraction0–1; pixel tối 0–255; cluster_min2–12; gap0,5–10; bật/tắt tilt/tối; moment style; scene intent; subject scope; representative quality/first. Gốc cụ thể đọc PARAMS, không lấy từ ảnh UI minh họa.

Vùng diff read-only tối đa cao83; dưới có impact. Footer Khôi phục mặc định/Xem ảnh ví dụ/Thử trên phiên đang xem/Lưu gu/Lưu cho lần quét sau/Đóng. Thử chỉ bật khi có phiên hoàn tất và run ID. Hộp Xem trước tác động 720×520 báo tổng đổi nhóm, sắp tự bỏ, cần phân tích lại, số đo đã lưu; Hủy/Áp dụng cho phiên này. Hộp ảnh ví dụ 680×620 chỉ đọc, không tự sửa snapshot.

### 12.3 Cài đặt chung

Dialog min 650×440, khi mở resize theo cửa sổ review giới hạn screen available. Margin18,15; gap12; sidebar rộng 172, gap body14. Tabs theo thứ tự **Tài khoản · Studio / API / Kết nối / Giao diện / Cài đặt Album / Phím tắt / Nâng cao**. Tab nhớ gần nhất, mặc định API. Mỗi trang là scroll area; nút Quay lại Lọc ảnh đóng dialog, bảo toàn gallery.

Các điều khiển thật:

- Tên Studio và email lưu local khi Lưu thông tin; email cần dạng cơ bản hợp lệ.
- Lưới/Xem lớn/Danh sách nối view đang hoạt động.
- Cỡ ô Nhỏ 194/Vừa250/Lớn308/Rất lớn 400 chỉ bật ở GRID.
- Nền Caro/Tối/Sáng: caro tile 24 với ô12 màu #323236/#404045; dark #101015; light #eeece8.
- Cỡ giao diện 50–110%, bước 5; mặc định 100. Chỉ scale font/padding trong QSS, không scale tọa độ canvas, thumbnail hay face evidence.
- Mở trang lấy key Google là mở URL qua OS; không tạo kết nối API.

Các điều khiển disabled có giải thích: theme/motion/hover animation, duyệt tờ, AI album, API nhập/hiện/dán, Calendar, DPI xuất album, sort/fit album, text color, xuất album, branding/logo/signature, PSD fonts, advanced album/branding, orphan cleanup, video. Không đặt chúng thành toggle hoạt động giả.

**Nguồn/kiểm thử:** [app.py: SettingsDialog](../src/otis_culling/app.py), [profile_editor.py](../src/otis_culling/desktop/profile_editor.py), [general_settings.py](../src/otis_culling/desktop/general_settings.py), [test_otis_filter_settings.py](../tests/ui/test_otis_filter_settings.py), [test_profile_editor032.py](../tests/ui/test_profile_editor032.py), [test_otis_general_settings.py](../tests/ui/test_otis_general_settings.py).

## 13. Lịch sử, lỗi, planner và transfer

| Màn | Hình học và controls | Hành vi bắt buộc |
|---|---|---|
| HistoryDialog | 650×500; list phiên; Mở lại nguồn/Bỏ khỏi lịch sử/Nối lại thư mục nguồn/Đóng; Gộp-tách nhiều nguồn/Lựa chọn đã học | Có marker Thiếu nguồn; mở snapshot; bỏ lịch sử hỏi No mặc định; relink đủ gốc |
| ErrorDialog | 680×520; mã, message, QTextEdit read-only, lỗi xuất; Thử lại/Lưu báo cáo lỗi/Đóng | Retry disabled nếu không callback; JSON/CSV xuất redacted, báo lỗi quyền ghi |
| MultiRootOrganizationDialog | 960×625; mode, multi-select phiên maxheight130; bảng 4 cột; conflict list maxheight104 | Preview-only; mode Gộp phiên/Tách theo phiên/Tách JPG-RAW; không commit file |
| TransferPlanDialog | 760×650, min 650×500; margin22,12,22,16 | Hai bước; cấu hình invalidates plan; chỉ COPY được commit |

Transfer bước 1 có hai thẻ **Sao chép COPY — Giữ nguyên ảnh trong thư mục nguồn** và **Di chuyển MOVE — Đang khóa trong phiên bản này**; combo nhóm ảnh, combo thao tác, nguồn read-only, đích/Chọn…, tên thư mục mới và preview path. Danh sách ảnh logic là nút mở/đóng list maxheight140.

Bước 2 title “Xác nhận chuyển ảnh”, step “2 · Xác nhận”, bảng **Tệp gốc / Tệp đích / Kích thước (bytes) / SHA-256**, chiều rộng ban đầu 216/216/100/172, không edit. Footer Mở thư mục đích/Quay lại/Hủy/Tiếp tục hoặc Xác nhận sao chép. Mở thư mục chỉ visible khi enabled sau kết quả xác minh. Xác nhận còn có QMessageBox Yes/No với No mặc định.

Khu recovery có combo giao dịch, **Tiếp tục khôi phục / Trả ảnh về nguồn**. Recovery-only ẩn phần cấu hình nguồn và dùng heading Khôi phục giao dịch hoặc Trả ảnh đạt về chỗ cũ. Nút khác nhau được gate theo state; không cho thực hiện khi chỉ chọn một dòng chưa xem/xác nhận plan.

Trong lúc worker COPY/recovery chạy, khóa các điều khiển có thể đổi plan; Hủy/close bị chặn theo thực thi hiện tại. Màn phải báo trạng thái thật từ worker, không dùng timer giả. Cách bảo vệ file và resume/rollback chi tiết thuộc tài liệu 03.

**Nguồn/kiểm thử:** [history_dialog.py](../src/otis_culling/desktop/history_dialog.py), [errors_page.py](../src/otis_culling/desktop/errors_page.py), [organization_dialog.py](../src/otis_culling/desktop/organization_dialog.py), [transfer_dialog.py](../src/otis_culling/desktop/transfer_dialog.py), [test_transfer_dialog_accessibility.py](../tests/ui/test_transfer_dialog_accessibility.py), [test_transfer_output_settings.py](../tests/ui/test_transfer_output_settings.py).

## 14. Empty state, lỗi và gate hiển thị

| Điều kiện | Text/biểu hiện chuẩn |
|---|---|
| Chưa chọn nguồn | “Chọn thư mục ảnh”; “Chọn thư mục ở thanh bên hoặc nhập đường dẫn phía trên.” |
| Đã chọn đủ, chưa phân tích | “Đã chọn thư mục”; “Bấm Phân tích để quét và phân tích ảnh.” |
| Hai gốc mới chọn một | “Chọn đủ nguồn ảnh”; “Chọn cả thư mục JPG và thư mục RAW.” |
| Quét xong nguồn rỗng theo trạng thái preview | “Thư mục chưa có ảnh”; “Chọn thư mục khác hoặc đổi chế độ JPG / RAW.” |
| Filter rỗng nhưng model có ảnh | “Không có ảnh phù hợp”; “Thay đổi bộ lọc để xem các ảnh khác.” |
| Card PENDING chưa thumbnail | “Chưa phân tích”; LIST dùng dấu gạch ngắn |
| Card UNSUPPORTED | “RAW không hỗ trợ” |
| Card UNREADABLE | “Không đọc được” |
| Card khác không thumbnail | “Không có ảnh xem trước” |
| Detail thiếu pixel | “Không thể xem trước ảnh này” |
| Evidence cần box nhưng thiếu | “Không có tọa độ khuôn mặt đã đo cho lỗi này.” |
| Lưu snapshot lỗi | “Chưa lưu được kết quả”; transfer off; progress≤99 |
| Target transfer có nguồn stale | Tooltip “Có ảnh đã thay đổi trong nhóm này. Hãy phân tích lại trước khi chuyển.” |
| Quay lại khi worker còn hoạt động | Báo phải dừng và hoàn tất trước khi quay lại |
| Đóng app khi worker chưa hết | “Đang dừng xử lý để đóng ứng dụng.”; poll rồi đóng |

Empty panel có transparent mouse events, icon folder32×32, title16px semibold, hint muted, center. Không đặt một panel phủ lên grid đang có rows hoặc live lanes. Footer status có word-wrap và minimum width 0; stats ẩn nếu summary status đã chứa đủ count để tránh lặp.

Gate transfer theo run saved/idle/count/target stale; group/merge/profile mỗi loại có gate riêng. Không lấy một biến “busy” rồi tắt mọi tính năng, vì bản hiện tại cho xem ảnh trong lúc phân tích và cho chuẩn bị lựa chọn nguồn lần sau.

## 15. Bàn phím, focus và accessibility

| Ngữ cảnh | Phím | Hành vi thực |
|---|---|---|
| Cây nguồn | Mũi tên | Điều hướng cây Qt |
| Cây nguồn | Enter | Chọn thư mục index hiện tại |
| Grid/List | Mũi tên | Di chuyển current index |
| Grid/List | Enter | Mở ảnh hiện tại |
| Grid/List | Space | Toggle quyết định giữ của ảnh hiện tại; bỏ auto-repeat |
| Grid/List | Escape | Bỏ selection batch |
| Grid/List | Delete | Tiêu thụ, không xóa file |
| Grid/List | Menu hoặc Shift+F10 | Menu thao tác ảnh; mở/giữ-bỏ/nhóm/peer/evidence tùy dữ liệu |
| Toàn cửa sổ review | Qt StandardKey Undo/Redo | Undo/Redo review; binding native hệ điều hành |
| Xem lớn | ←/→ | Trước/sau, quay vòng trong filter |
| Xem lớn | Escape | Trở lại GRID/LIST trước đó, focus grid |
| PhotoDetailDialog | ←/→ | Trước/sau, dừng ở hai đầu |
| PhotoDetailDialog | Ctrl+wheel | Zoom trên pane ảnh |
| Dialog | Escape/X | Theo reject/dismiss của dialog; transfer đang chạy có thể không cho đóng |

Không tự thêm K/R, số 1–5, F toàn màn hình hoặc phím Delete xóa ảnh như phần mềm culling khác. Shortcut phải theo context, đặc biệt khi ở ô gõ hoặc hộp cài đặt; không để Undo global sửa gallery khi người dùng đang nhập trong modal.

Accessible name của count buttons được cập nhật cùng text, không giữ “Đạt 0” từ lúc tạo. Grid có description nêu arrow/Enter/Space/Menu. Vùng compare nêu rõ mục tiêu bên trái; labels metadata/paths dùng PlainText để tên file không được hiểu như rich text. Đường dẫn có thể chọn text trong Xem lớn.

High-contrast lấy Windows SPI_GETHIGHCONTRAST: nền đen, chữ trắng, focus #FFD740, accent #00E5FF; disabled #B5B5B5. Các control focusable được thêm border2px; card vòng focus vẫn khác selection. Không thay khác biệt màu bằng một trạng thái duy nhất rồi mất ý nghĩa.

**Nguồn/kiểm thử:** [accessibility.py](../src/otis_culling/desktop/accessibility.py), [photo_grid.py: keyPressEvent, _show_card_keyboard_menu](../src/otis_culling/photo_grid.py), [test_keyboard_and_high_contrast.py](../tests/ui/test_keyboard_and_high_contrast.py), [test_dynamic_accessible_counters.py](../tests/ui/test_dynamic_accessible_counters.py).

## 16. Map kiểm chứng khi dựng lại

| Nhóm kiểm chứng | Kiểm thử nguồn tiêu biểu | Điều cần quan sát ngoài assertion |
|---|---|---|
| Card/selection/hover | [test_photo_card_hover_actions.py](../tests/ui/test_photo_card_hover_actions.py), [test_hover_real_visual_transition.py](../tests/ui/test_hover_real_visual_transition.py) | Hover hiện CTA thật; selection không dim; hitbox khớp hình |
| Badge/ROI | [test_compact_issue_badges.py](../tests/ui/test_compact_issue_badges.py), [test_face_roi_transform.py](../tests/ui/test_face_roi_transform.py) | Không chồng controls; vùng theo đúng letterbox/EXIF và đúng người |
| Filter/đếm | [test_review_evidence_rc2.py](../tests/ui/test_review_evidence_rc2.py), [test_032_review_order.py](../tests/ui/test_032_review_order.py) | Tag preload ổn định; không peer ngoại tab làm tăng count |
| Detail | [test_detail_compare033.py](../tests/ui/test_detail_compare033.py), [test_detail_navigation_zoom.py](../tests/ui/test_detail_navigation_zoom.py) | Hai ảnh đúng liên kết; nút chỉ đổi bên trái; zoom không crop sai |
| Dismissal/lifecycle | [test_detail_outside_click.py](../tests/ui/test_detail_outside_click.py), [test_otis_detail_shutdown.py](../tests/ui/test_otis_detail_shutdown.py) | Không click xuyên; không QThread destroyed while running |
| Live | [test_live_preview_workflow.py](../tests/ui/test_live_preview_workflow.py), [test_terminal_analysis_queue.py](../tests/ui/test_terminal_analysis_queue.py) | Có thumbnail thật, pause/resume đúng; sự kiện cũ không ghi lên run mới |
| Settings | [test_profile_editor032.py](../tests/ui/test_profile_editor032.py), [test_otis_general_settings.py](../tests/ui/test_otis_general_settings.py) | Footer không che field; Hủy không lưu; controls chưa tích hợp disabled |
| History/transfer | [test_history_evidence_freshness.py](../tests/ui/test_history_evidence_freshness.py), [test_transfer_dialog_accessibility.py](../tests/ui/test_transfer_dialog_accessibility.py) | Pixel stale không xuất hiện; source→đích đọc được; xác nhận rõ target |

Các ảnh Qt offscreen từ fixture dưới đây chứng minh layout vẽ từ source chuẩn trong các trạng thái đã dựng. Chúng không chứng minh độ chính xác model, xử lý album thật hoặc UIA ở mọi DPI. Kết quả kiểm chứng EXE và các gate chạy được phân biệt trong [tài liệu 05](05_BUILD_KIEM_THU_VA_TAI_TAO.md).

### 16.1 Bộ ảnh tham khảo đi cùng source

Sáu ảnh được chụp từ source hiện tại bằng [tools/capture_spec_screenshots.py](../tools/capture_spec_screenshots.py), workflow 3, Qt Fusion ở chế độ offscreen. Font chữ phụ thuộc máy chụp: trên Windows là Segoe UI, trên máy khác có thể là font thay thế; bố cục và nội dung không đổi. Chạy lại công cụ này mỗi khi giao diện thay đổi. Mỗi ảnh nguồn có chữ **SYNTHETIC UI FIXTURE**; 12 record và quyết định 6 Đạt/3 Duyệt/3 Lỗi được gán rõ trong fixture, không qua model. Snapshot được lưu vào catalog tạm để hiển thị gate UI đúng cấu trúc; không thực hiện COPY hay MOVE.

Session, catalog, INI và LOCALAPPDATA thumbnail cache của lần chụp cuối nằm trong TemporaryDirectory. Sidebar trong sáu ảnh source được khoanh về thư mục fixture để tránh lẫn thư mục cá nhân; sidebar mặc định sản phẩm vẫn bắt đầu từ home, như mô tả ở mục 4. [Provenance JSON](assets/ui-fixture-provenance.json) ghi thời điểm chụp, kích thước, SHA-256 từng PNG, category và nhãn đếm của các view gallery. Các tab/view được chuyển qua nút native; nhãn count được kiểm đối chiếu với filter index trước khi chấp nhận ảnh.

| Ảnh | Cần đối chiếu |
|---|---|
| [Lưới](assets/ui-fixture-grid.png) | Đạt 6, card giữ tỷ lệ, relation và badge, thumbnail đa tỷ lệ |
| [Danh sách](assets/ui-fixture-list.png) | Lỗi 3, bố cục hàng và dấu hiệu theo category |
| [Xem lớn](assets/ui-fixture-large.png) | Đạt 6/Mọi ảnh 6; ảnh đơn, panel phải, batch bar |
| [Chi tiết đối chiếu](assets/ui-fixture-detail.png) | Ảnh dư bên trái, đại diện được đặt tên bên phải, bằng chứng mở |
| [Gu lọc](assets/ui-fixture-profile.png) | ProfileEditor nền sáng, form và footer; Ít duyệt là lựa chọn hồ sơ đang hiển thị, không thay mode Lọc tiêu chuẩn khi gu cá nhân tắt |
| [Cài đặt chung](assets/ui-fixture-general.png) | Tab Giao diện, navigation, nhóm form và controls chưa tích hợp |

**Lưới — fixture 6 ảnh đạt**

![Lưới native hiện tại, fixture tổng hợp và 6 ảnh đạt](assets/ui-fixture-grid.png)

**Danh sách — fixture 3 ảnh lỗi**

![Danh sách native hiện tại, fixture tổng hợp và 3 ảnh lỗi](assets/ui-fixture-list.png)

**Xem lớn — một ảnh trong 6 ảnh đạt**

![Xem lớn native hiện tại, ảnh fit và panel thông tin](assets/ui-fixture-large.png)

**Chi tiết — so đúng ảnh đại diện, thao tác nhắm ảnh bên trái**

![Chi tiết native hiện tại với hai ảnh fixture và phần bằng chứng](assets/ui-fixture-detail.png)

**Gu lọc — Qt palette hiện hành của ProfileEditor**

![ProfileEditor native hiện tại với nền sáng](assets/ui-fixture-profile.png)

**Cài đặt chung — tab Giao diện**

![Cài đặt chung native hiện tại ở tab Giao diện](assets/ui-fixture-general.png)

## 17. Các sai lệch phải tránh khi dùng hồ sơ cũ

1. **HTML không phải runtime.** Không lấy DOM/CSS hoặc state giả lập làm implementation, rồi giữ engine rời UI.
2. **Workflow2 không phải bản hiện tại.** Explicit workflow 3 khi mở MainWindow; kiểm test nào vẫn dùng default2.
3. **Không nhầm tab.** bản hiện tại final Đạt/Duyệt/Lỗi, ALL hidden; không tái tạo mặc định Tất cả/Lỗi/Đạt của ứng dụng tham chiếu cũ.
4. **Không nhầm kiểu viewer.** Xem lớn là inline fit ảnh đơn và wrap điều hướng; detail là overlay có source verification, peer, pan/zoom và điều hướng không wrap.
5. **Không đánh đồng ba viền.** Viền decision, selection và keyboard focus tách nhau; badge/ROI có palette lỗi riêng.
6. **Không bỏ lớp dim thật.** GRID hiện tại có lớp đen 92/255 thêm sau gray+35%; dùng source hiện hành khi cần parity.
7. **Không phát minh tooltip card.** Delegate hiện tại nuốt tooltip; caption vẫn là hợp đồng tên file.
8. **Không xóa tag khi giữ tay.** Quyết định và dấu hiệu độc lập; đếm theo index và effective outcome.
9. **Không chọn peer tùy ý.** Peer/representative/merge donor có danh tính; lời giải thích phải cùng ảnh đối chiếu.
10. **Không tạo ROI giả.** Thiếu đo hoặc nguồn stale phải báo rõ; chỉ khoanh chủ thể của bằng chứng.
11. **Không nhân đôi control placeholder.** Menu thật không có mọi action của registry cũ; VisionDialog chưa là entry công khai.
12. **Không báo thành công theo animation.** Snapshot/review/COPY đều có kết quả lưu hoặc worker thật trước thay đổi trạng thái.

Bản tái tạo đạt chức năng khi cùng một hành động tạo cùng dữ liệu và cùng trạng thái hiển thị. Bản tái tạo đạt hình thức khi các vùng, mật độ chữ, thứ tự nhãn, trạng thái hover/focus, crop và đường thoát khớp các hợp đồng trên trong phạm vi DPI đã kiểm chứng.


## Bổ sung 24/12/2026 · Gu trên nhánh V3

Trong Số ảnh Đạt, mục “Mục tiêu 25–30% ảnh Đạt” độc lập với bật/tắt Ngân sách giữ ảnh. Bật mục tiêu ẩn Fit cứng. Tắt mục tiêu trở về Theo nội dung và cho phép chọn Fit chính xác nếu muốn. Khi tắt Ngân sách giữ ảnh, công tắc tỷ lệ bị vô hiệu. Phần tóm tắt nêu thiếu/vượt mốc. Gu factory mới dùng v9. Bản đã lưu vẫn giữ lựa chọn cũ cho tới khi chủ động chuyển. Kiểm tra riêng hiển thị, lưu, mở lại, áp dụng và lọc lại trên máy owner.
