# 01 — Sản phẩm và chức năng OTIS_CULLING

**Loại tài liệu:** đặc tả sản phẩm theo mã hiện có, dùng để tiếp tục phát triển hoặc tái tạo hành vi.  
**Phạm vi:** OTIS_CULLING, bản phát hành đầu tiên. Số hiệu nội bộ `1.0.0` chỉ nằm trong metadata, không hiển thị trên giao diện và tên tệp. Hành vi phân tích, duyệt và COPY giữ đúng baseline đã chọn trước khi đổi tên dự án.  
**Phạm vi xác minh của tài liệu này:** đọc mã nguồn và các kiểm thử có sẵn; việc có một kiểm thử không phải là bằng chứng kiểm thử đó vừa chạy hoặc đã đạt trên EXE. Kết quả chạy thực tế được ghi ở tài liệu 05.

Đọc [02 — Giao diện và tương tác](02_GIAO_DIEN_VA_TUONG_TAC.md) để dựng màn hình; [03 — Kiến trúc, source và dữ liệu](03_KIEN_TRUC_SOURCE_VA_DU_LIEU.md) để nối dịch vụ; [04 — Models và thuật toán](04_MODELS_VA_THUAT_TOAN.md) để tái tạo phép đo và chính sách; [05 — Build, kiểm thử và tái tạo](05_BUILD_KIEM_THU_VA_TAI_TAO.md) để xác nhận môi trường và bằng chứng chạy. Tài liệu này định nghĩa người dùng làm được gì, tác động của mỗi luồng và những điều không được suy diễn từ bản thiết kế cũ.

## 1. Sản phẩm giải quyết việc gì

OTIS_CULLING là ứng dụng Windows native bằng PySide6 để studio, nhiếp ảnh gia và người chọn ảnh hậu kỳ rà một buổi chụp nhiều ảnh. Đơn vị làm việc là ảnh nguồn có danh tính và các tệp cùng họ như JPG/RAW/XMP; không phải một trang album. Ứng dụng phân tích chất lượng và quan hệ giữa các tấm, đề xuất giữ hoặc bỏ, đưa trường hợp cần đánh giá vào hàng chờ, rồi để người dùng xem bằng chứng, sửa quyết định và sao chép bộ tệp đã chọn.

Ba công việc chính là: loại bớt ảnh thay thế được trong cùng khoảnh khắc; phát hiện vấn đề kỹ thuật tại đúng chủ thể; và bảo toàn biến thể có giá trị về biểu cảm, tư thế, cử chỉ hoặc bố cục. Cùng cảnh, giống nhau và trùng đã xác nhận là các quan hệ khác nhau. Một ảnh có thể có nhiều dấu hiệu nhưng chỉ có một kết quả giao ảnh tại một thời điểm. Người phát triển tiếp phải giữ được sự phân biệt này; gom mọi ảnh gần nhau thành một nhóm rồi chọn tấm nét nhất sẽ không tái tạo bản hiện tại.

Người dùng chính có thể làm việc theo ba cách. Người cần giao nhanh chọn nguồn, chạy lọc tiêu chuẩn, kiểm lại các tấm cần duyệt và COPY ảnh đạt. Người chọn ảnh kỹ dùng so hai ảnh, so cảnh, vùng mặt/mắt/tay và lựa chọn đại diện. Studio có quy trình riêng bật gu cá nhân, quản lý hồ sơ, thử tác động lên một phiên đã lưu và xác nhận áp dụng. Các chức năng ghép mặt ở đây lập kế hoạch hậu kỳ và bảo vệ ảnh nguồn; chúng không tạo một ảnh ghép hoàn chỉnh.

**Bằng chứng triển khai:** [app.py: main, MainWindow](../src/otis_culling/app.py), [core.py: PhotoAsset, policy_disposition](../src/otis_culling/core.py), [detail_decision.py](../src/otis_culling/desktop/detail_decision.py), [scene_review.py](../src/otis_culling/desktop/scene_review.py), [merge_review.py](../src/otis_culling/desktop/merge_review.py).

## 2. Ranh giới của bản bản hiện tại phải giữ nguyên

### 2.1 Chạy native và xử lý cục bộ

Điểm vào thực tế là `app.main()`: tạo QApplication, cài icon, chọn Qt Fusion và mở `MainWindow(workflow_version=3)`. Hàm khởi tạo MainWindow vẫn có giá trị mặc định workflow 2 để phục vụ khả năng tương thích và kiểm thử. Tái tạo bằng `MainWindow()` mà không truyền workflow 3 có thể cho hành vi cũ.

Đường đi chọn nguồn, quét, phân tích và duyệt đọc tệp nguồn; dữ liệu ứng dụng, thumbnail, snapshot, quyết định và lịch sử nằm trong kho cục bộ. Cài đặt API có một liên kết mở trang Google AI Studio, nhưng ô API key, nút hiện/dán key và kết nối Calendar bị vô hiệu hóa trong native. Không có luồng đăng nhập, gửi ảnh lên Google hoặc tạo album chỉ vì các hàng đó hiện trong Cài đặt chung.

**Nguồn:** [app.py: main, SessionStore](../src/otis_culling/app.py), [general_settings.py: _build_api, _build_album, _build_advanced](../src/otis_culling/desktop/general_settings.py); kiểm thử có sẵn [test_otis_general_settings.py](../tests/ui/test_otis_general_settings.py).

### 2.2 Chuyển tệp: COPY có thật, MOVE bị khóa

Giao diện còn giữ giá trị cấu hình mặc định `transfer_mode="MOVE"`, nhưng đường đi sản phẩm chỉ lập và xác nhận kế hoạch COPY. Thẻ Di chuyển có thông báo khóa. Không được đổi kết luận này thành “MOVE đã hoàn thành” vì tồn tại MoveService, patch thử nghiệm hay ảnh HTML có nút Di chuyển. Tương tự, planner gộp/tách phiên là xem trước; không có nút commit tổ chức lại tệp trong planner.

Không tự đổi đích hoặc ghi đè khi trùng tên. Việc một dataclass có trường collision policy không có nghĩa đường COPY hiện tại tự đổi tên. Hành vi thực phải theo preflight và dịch vụ được gọi từ TransferPlanDialog.

**Nguồn:** [transfer_dialog.py: preview_plan, confirm_copy](../src/otis_culling/desktop/transfer_dialog.py), [organization_dialog.py](../src/otis_culling/desktop/organization_dialog.py), [move_transaction.py](../src/otis_culling/transfers/move_transaction.py); kiểm thử [test_acceptance_transfer_actions.py](../tests/ui/test_acceptance_transfer_actions.py), [test_multi_root_organization_dialog.py](../tests/ui/test_multi_root_organization_dialog.py).

### 2.3 Không đồng nhất “có module” với “người dùng mở được”

Menu cảnh mở bảng ý nghĩa nhãn và công cụ ghép mặt.

Không tuyên bố mọi camera RAW, mọi model provider, mọi tiêu chí chất lượng hoặc mọi action trong registry lịch sử đều đã được xác nhận. Bản hiện tại có nhiều lớp tiến hóa; “có tên trong registry”, “có handler”, “có kiểm thử” và “đã chạy đạt trên đúng EXE” là bốn mức bằng chứng riêng.

**Nguồn:** [studio_menu.py: add_scene_actions](../src/otis_culling/desktop/studio_menu.py), [otis_actions.py: GalleryActions.__init__](../src/otis_culling/desktop/otis_actions.py).

## 3. Các khái niệm người dùng và trạng thái bắt buộc

| Khái niệm | Nghĩa trong bản hiện tại | Hệ quả đối với UI |
|---|---|---|
| Nguồn đang chọn | `_selected_jpg/_selected_raw`, chuẩn bị cho lần phân tích tiếp theo | Có thể thay lựa chọn mà không biến nó thành nguồn của phiên đang chạy |
| Nguồn của phiên | `source_folder/raw_folder`, đi cùng run settings/snapshot | Lịch sử, quyết định và COPY phải dùng nguồn của đúng phiên |
| Trạng thái đọc/phân tích | `OK`, `PENDING`, `UNREADABLE`, `UNSUPPORTED` | Không đồng nghĩa với Giữ/Bỏ |
| Kết quả giao ảnh | `record_outcome` trả True, False hoặc None | True vào Đạt, False vào Lỗi; None cần phân biệt duyệt với thiếu phép đo |
| Disposition | `keep/review/reject/technical/source` | Bộ lọc ba tab chỉ phân vùng keep/review/reject; technical/source được báo riêng |
| Lý do chính | Một mã từ `primary_reason` | Mỗi ảnh có đúng một lý do chính để thống kê |
| Dấu hiệu | Tập từ `tags`, có thể chứa nhiều mã | Một ảnh được đếm trong nhiều dấu hiệu; không cộng các dấu hiệu thành tổng ảnh |
| Cảnh | `group_id/scene_id`, loạt ảnh có quan hệ | Cùng cảnh chưa đủ để kết luận có thể thay thế nhau |
| Bộ trùng/khoảnh khắc | `burst_v3.set_id` với trạng thái quan hệ | Có thể có đại diện và các ảnh dư; cần giữ đúng liên kết |
| Đại diện | `representative_id` và tên tệp đi kèm | Ảnh bỏ phải dẫn về tấm được giữ thật, không lấy một hàng kế cận bất kỳ |
| Quyết định tay | `PhotoDecision.override`, revision và lịch sử thao tác | Lưu thành giao dịch; chỉ đổi màn hình sau khi lưu thành công |
| Nguồn ghép | `merge_protected` và kế hoạch mặt | Ảnh nền/ảnh cho mặt được giữ làm đầu vào hậu kỳ |
| Bằng chứng cũ | Fingerprint, source/model/measurement không còn khớp | Giữ lịch sử nhưng không vẽ pixel mới với ROI cũ; yêu cầu phân tích lại |

**Nguồn:** [core.py](../src/otis_culling/core.py), [review_filters.py](../src/otis_culling/desktop/review_filters.py), [photo_grid.py: PhotoListModel](../src/otis_culling/photo_grid.py), [app.py: _selected_source_matches_run, _history_stale](../src/otis_culling/app.py).

Công thức đếm ở cuối phiên là **Tổng ảnh = Đạt + Lỗi + Cần duyệt + Chưa phân loại**. “Chưa phân loại” có thể khác 0; không ép nó vào Đạt. Khi có kết quả thuộc ba nhóm, bản hiện tại chuyển khỏi trạng thái nội bộ ALL sang KEEP trước, nếu rỗng thì REVIEW, rồi REJECT. Nút Tất cả vẫn tồn tại trong code nhưng bị ẩn ở workflow 3. Nhãn tab sau khi cập nhật là **Đạt N / Duyệt N / Lỗi N**; phần tổng kết vẫn dùng “Cần duyệt”.

**Kiểm thử có sẵn:** [test_review_outcome_filters.py](../tests/ui/test_review_outcome_filters.py), [test_effective_review_summary.py](../tests/ui/test_effective_review_summary.py), [test_review_evidence_rc2.py](../tests/ui/test_review_evidence_rc2.py).

## 4. Ma trận chức năng hiện hành

“Có” dưới đây nghĩa là có đường gọi trong native/source chuẩn. Cột kiểm thử chỉ chỉ vị trí kiểm thử hiện hữu, không xác nhận kết quả thực thi mới.

| Chức năng | Hành vi hiện hành và phạm vi | Điểm nối / kiểm thử |
|---|---|---|
| Chọn một nguồn | Cây thư mục, Duyệt thư mục hoặc nhập đường dẫn; chọn trước, bấm Phân tích mới quét | [app.py: _confirm_source, start_analysis](../src/otis_culling/app.py); [test_v3_source_confirmation.py](../tests/ui/test_v3_source_confirmation.py) |
| JPG/RAW hai gốc | Ba lựa chọn JPG + RAW, Chỉ RAW, JPG + RAW · Hai thư mục; chế độ hai thư mục yêu cầu đủ hai gốc | [otis_shell.py: make_sourcebar](../src/otis_culling/desktop/otis_shell.py); [test_acceptance_source_controls.py](../tests/ui/test_acceptance_source_controls.py) |
| Ghim/lọc thư mục | Lưu ghim cục bộ; tìm trong thư mục đã nạp, nguồn hiện tại và nguồn lịch sử | [otis_actions.py: SourceFolders](../src/otis_culling/desktop/otis_actions.py); [test_otis_actions.py](../tests/ui/test_otis_actions.py) |
| Quét và ghép họ tệp | Inventory và các thành viên liên quan phải giữ danh tính; xung đột ghép có trạng thái riêng | [sources/scanner.py](../src/otis_culling/sources/scanner.py), [pairing.py](../src/otis_culling/sources/pairing.py); [test_raw_pairing.py](../tests/test_raw_pairing.py) |
| Phân tích streaming | Đếm tìm thấy và phân tích độc lập; đưa kết quả từng ảnh và nhóm vào UI | [app.py: AnalysisWorker, _analysis_live_photo](../src/otis_culling/app.py); [test_streaming.py](../tests/test_streaming.py) |
| Pause/Resume/Stop/Retry | Tạm dừng worker; tiếp tục; dừng có checkpoint; retry kiểm lại nguồn và điều kiện cache | [app.py: pause_analysis, resume_analysis, cancel_analysis, retry_analysis](../src/otis_culling/app.py); [test_analysis_retry_and_live_groups.py](../tests/ui/test_analysis_retry_and_live_groups.py) |
| Duyệt trong lúc chạy | Làn live, hover, mở ảnh và Duyệt ngay; kết quả tạm không phải phiên đã commit | [live_lanes.py](../src/otis_culling/desktop/live_lanes.py); [test_live_preview_workflow.py](../tests/ui/test_live_preview_workflow.py) |
| Lưới/Danh sách/Xem lớn | Cùng model/filter, giữ anchor và lựa chọn theo asset ID | [photo_grid.py](../src/otis_culling/photo_grid.py), [large_review.py](../src/otis_culling/desktop/large_review.py); [test_results_three_view_modes.py](../tests/ui/test_results_three_view_modes.py) |
| Phân vùng kết quả | Ba tab đúng disposition; ảnh liên quan không lẫn vào count của tab | [review_filters.py](../src/otis_culling/desktop/review_filters.py); [test_review_evidence_rc2.py](../tests/ui/test_review_evidence_rc2.py) |
| Lọc dấu hiệu/lý do | Tạo lựa chọn trước, giữ vị trí; count đọc từ index, cập nhật từng ảnh | [otis_shell.py: GalleryFilterControls](../src/otis_culling/desktop/otis_shell.py); [test_review_evidence_rc2.py](../tests/ui/test_review_evidence_rc2.py) |
| Giữ/Bỏ từng ảnh | Card, bàn phím, Xem lớn, chi tiết, so cảnh dùng cùng lệnh lưu | [app.py: set_manual_choice](../src/otis_culling/app.py); [test_detail_live_decision.py](../tests/ui/test_detail_live_decision.py) |
| Giữ/Bỏ hàng loạt | Một giao dịch, một bước Undo; nếu có ảnh chưa OK thì cả lô không đổi | [app.py: bulk_set_selected](../src/otis_culling/app.py); [test_batch_atomic_selection.py](../tests/ui/test_batch_atomic_selection.py) |
| Undo/Redo quyết định | Lưu bền, theo run, kiểm revision; không phải rollback tệp đã COPY | [desktop/review_controller.py](../src/otis_culling/desktop/review_controller.py); [test_catalog_review_undo_bulk.py](../tests/integration/test_catalog_review_undo_bulk.py) |
| Chi tiết/so hai ảnh | Ảnh trái là mục tiêu; phải xác minh nguồn; Fit/100%/zoom/pan và lý do | [detail_dialog.py](../src/otis_culling/desktop/detail_dialog.py); [test_detail_compare033.py](../tests/ui/test_detail_compare033.py) |
| Bằng chứng theo chủ thể | Chỉ vẽ vùng đã đo; chọn đúng người gây quyết định, mắt trái/phải thuộc người trong ảnh | [detail_decision.py](../src/otis_culling/desktop/detail_decision.py); [test_detail_compare033.py](../tests/ui/test_detail_compare033.py) |
| So cảnh/đổi đại diện | Chọn nhóm hoặc bộ, ảnh đối chiếu, người, toàn ảnh/thân/mặt/tay; đổi đại diện có guard | [scene_review.py](../src/otis_culling/desktop/scene_review.py); [test_v3_representative.py](../tests/ui/test_v3_representative.py) |
| Quota nhóm kiểu cũ | Giữ N hoặc %, dựa số đo lưu; vẫn có UI cho snapshot không có burst_v3 | [group_review.py](../src/otis_culling/desktop/group_review.py); [test_group_evidence_and_percent_quota.py](../tests/ui/test_group_evidence_and_percent_quota.py) |
| Người và góc máy | Đặt ý đồ, vai trò, ghi nhận che mặt, chấp nhận góc; áp dụng cho cảnh đã xác nhận | [subject_controls.py](../src/otis_culling/desktop/subject_controls.py); [test_v3_subject_controls.py](../tests/ui/test_v3_subject_controls.py) |
| Kế hoạch ghép mặt | Chọn nền/target/donor, ghim/gỡ/Undo; xuất bàn giao retouch, không render ảnh ghép | [desktop/merge_review.py](../src/otis_culling/desktop/merge_review.py), [culling/merge_review.py](../src/otis_culling/culling/merge_review.py) |
| Gu cá nhân | Công tắc opt-in; quản lý hồ sơ/mode/rules, snapshot phiên, thử rồi áp dụng | [profile_editor.py](../src/otis_culling/desktop/profile_editor.py); [test_profile_editor032.py](../tests/ui/test_profile_editor032.py) |
| Gu của studio | Buổi chụp, so cặp, gợi ý có thể giữ, sửa nhãn mắt; có điều kiện học và kiểm định | [studio_preferences.py](../src/otis_culling/desktop/studio_preferences.py); [test_v3_studio_preferences_dialog.py](../tests/ui/test_v3_studio_preferences_dialog.py) |
| Lịch sử và relink | Mở snapshot, phát hiện nguồn thiếu/đổi, nối lại nguồn kiểm chứng, bỏ lịch sử có xác nhận | [history_dialog.py](../src/otis_culling/desktop/history_dialog.py); [test_history_snapshot_reopen.py](../tests/ui/test_history_snapshot_reopen.py) |
| Chẩn đoán và báo cáo | Xem mã lỗi/chi tiết, Thử lại, xuất JSON/CSV ở nơi người dùng chọn | [errors_page.py](../src/otis_culling/desktop/errors_page.py); [test_errors_dialog_functional.py](../tests/ui/test_errors_dialog_functional.py) |
| COPY | Thiết lập → preview bất biến → xác nhận → worker → kết quả; gồm cả companion | [transfer_dialog.py](../src/otis_culling/desktop/transfer_dialog.py); [test_transfer_dialog_functional.py](../tests/ui/test_transfer_dialog_functional.py) |
| Khôi phục giao dịch | Xem giao dịch và plan rồi xác nhận resume/return theo state; mở được ngoài phiên phân tích | [transfer_dialog.py: _confirm_recovery](../src/otis_culling/desktop/transfer_dialog.py); [test_transfer_recovery_workflow.py](../tests/ui/test_transfer_recovery_workflow.py) |
| Gộp/tách phiên | Chỉ xem trước gộp phiên, tách phiên hoặc tách JPG/RAW; hiển thị conflict | [organization_dialog.py](../src/otis_culling/desktop/organization_dialog.py); [test_multi_root_organization_dialog.py](../tests/ui/test_multi_root_organization_dialog.py) |
| Cài đặt chung | View/cỡ ô/nền preview/cỡ chữ-padding và liên hệ Studio có thật; phần khác bị khóa rõ ràng | [general_settings.py](../src/otis_culling/desktop/general_settings.py); [test_otis_general_settings.py](../tests/ui/test_otis_general_settings.py) |

## 5. Luồng 1 — Chọn nguồn và bắt đầu đúng phiên

1. Người dùng chọn một trong ba chế độ. Chuyển chế độ xóa lựa chọn gốc đang chuẩn bị, nhưng không sửa nguồn và kết quả của phiên đang hoạt động.
2. Chọn bằng cây thư mục, picker hoặc nhập đường dẫn rồi Enter. Native kiểm thư mục tồn tại, đọc được; không nhận symlink/junction làm gốc.
3. Một click cây chọn nguồn sau khoảng double-click của hệ thống; double-click mở/đóng nhánh. Đây không phải thao tác tự quét. Nguồn đã chọn được hiển thị cùng thông báo “Nguồn đã chọn. Bấm Phân tích để bắt đầu.”
4. Trong chế độ hai gốc, Phân tích chỉ bật khi đã chọn đủ JPG và RAW. Một gốc duy nhất không tự bổ sung gốc còn lại.
5. Khi bấm Phân tích, ứng dụng kiểm lại gốc, đóng băng source_mode và cấu hình chạy, lấy gu hiệu lực, xóa model của lần mới và cấp generation mới.
6. Nguồn đang chọn có thể thay trong lúc phân tích cũ chạy. Worker cũ tiếp tục với bộ gốc đã chốt; nút Phân tích vẫn bị gate cho tới idle. Không ghi kết quả cũ vào nguồn mới.

Đừng tái tạo từ FLOW-01 cũ rằng chọn thư mục phải quét trước rồi chờ preview mới bật Phân tích. Đó là hành vi workflow cũ. Trong bản hiện tại, `_refresh_source_preview` của workflow 3 trở về `_selection_changed`.

**Nguồn/kiểm thử:** [app.py: _source_mode_changed, _confirm_source, start_analysis](../src/otis_culling/app.py), [otis_shell.py: SourceTree](../src/otis_culling/desktop/otis_shell.py), [test_v3_source_confirmation.py](../tests/ui/test_v3_source_confirmation.py).

## 6. Luồng 2 — Phân tích, duyệt sớm và kết thúc

Trong bản hiện tại streaming, thông báo chính là **“Tìm và phân tích ảnh”** với **“Đã tìm N · Đã phân tích M”**. Bảng live vẫn trình bày ba hàng Quét thư mục, Chấm ảnh, Dựng kết quả. Tổng tìm thấy có thể tăng trong lúc phân tích; chưa enumerate xong không được coi 100% là hoàn tất.

Kết quả ảnh và nhóm đến dần. Các callback phải được kiểm theo worker/run/generation hiện hành. Màn live giữ một tập gần đây có giới hạn; count của các làn này không phải thống kê toàn bộ album. Duyệt ngay hoặc mở ảnh ở làn cho phép xem trước khi việc phân tích kết thúc. Quan hệ PROVISIONAL phải được thể hiện là tạm gom, không được gắn chắc một ảnh đại diện cuối cùng.

Tạm dừng chỉ có tác dụng khi worker đang chạy; Tiếp tục resume worker đang pause hoặc gọi retry với checkpoint sau khi worker đã dừng. Dừng làm `analysis_finished=False`, vô hiệu pause/resume/cancel tại lúc yêu cầu, bỏ queued event không còn hợp lệ, lưu khả năng tiếp tục và chỉ cho retry khi worker thực sự idle. Không hiển thị một phiên “đã xong” vì nhận muộn một completed signal cũ.

Kết thúc đúng có hai điều kiện: đã có kết quả và lưu snapshot thành công. `_analysis_done` khôi phục lựa chọn đã lưu, giải quyết quan hệ/nguồn ghép, rồi gọi `session_catalog.record_run`. Chỉ sau bước lưu này mới đặt run ID, completed/100%, `analysis_finished=True` và mở điều kiện chuyển tệp. Nếu lưu thất bại, progress tối đa 99%, nhãn “Chưa lưu được kết quả”, không có active run ID và nút transfer bị khóa. Nếu nguồn rỗng, báo không tìm thấy ảnh hoặc lỗi truy cập, cho thử lại; không ghi một thành công 0/0.

**Nguồn:** [app.py: _accept_analysis_event, _analysis_done, cancel_analysis, closeEvent](../src/otis_culling/app.py), [live_lanes.py](../src/otis_culling/desktop/live_lanes.py).  
**Kiểm thử:** [test_terminal_analysis_queue.py](../tests/ui/test_terminal_analysis_queue.py), [test_session_lifecycle_atomicity.py](../tests/ui/test_session_lifecycle_atomicity.py), [test_stale_worker_events.py](../tests/ui/test_stale_worker_events.py).

## 7. Luồng 3 — Duyệt kết quả, nhãn và chọn ảnh

### 7.1 Duyệt theo kết quả rồi theo bằng chứng

Chọn tab chỉ thay tập ảnh đang xem. Chọn tab mới reset dấu hiệu về ANY. Một ảnh vừa Mờ vừa Nhắm mắt vẫn có cả hai tag; Đạt/Lỗi/Cần duyệt tính ảnh riêng biệt theo kết quả hiệu lực. Giữ tay không xóa phép đo cũ. Vì vậy một ảnh “Bạn đã giữ” vẫn có thể xuất hiện trong dấu hiệu Nhắm mắt ở tab Đạt.

Bộ lọc phụ tách **Lý do chính · mỗi ảnh một lý do** và **Dấu hiệu · một ảnh có thể có nhiều**. Các lựa chọn được tạo ngay khi dựng UI, bao gồm count 0; update chỉ thay con số, không dựng lại cả combo khi đổi tab. Mã không biết trong catalog nhập vào được bổ sung ổn định. Các tag OPEN_EYES, SHARP_SUBJECT, REPRESENTATIVE bị ẩn khỏi dải dấu hiệu gallery; nguyên nhân đại diện vẫn có lựa chọn “Chọn từ nhóm trùng”.

Thứ tự ảnh có ý nghĩa: xếp quan hệ đại diện, peer và base/donor gần nhau trong thứ tự chụp. Trong tab kết quả hiện tại, ảnh đối chiếu nằm ngoài kết quả không được chèn vào để làm sai số tab. Hộp chi tiết có thể tìm peer từ toàn bộ model, kể cả peer ở tab khác.

### 7.2 Quyết định thủ công và batch

Giữ/Bỏ qua các mặt UI phải dùng cùng lệnh `set_manual_choice` hoặc `bulk_set_selected`; không sửa field ngay trong painter. Lệnh từng ảnh chấp nhận OK và PENDING; ảnh không đọc được hoặc chưa hỗ trợ không cho quyết định từ nút này. Lệnh hàng loạt yêu cầu mọi ảnh được chọn là OK. Nếu một ảnh không đạt điều kiện, thông báo rõ và không đổi ảnh nào.

Selection là một tập ID riêng với quyết định Giữ/Bỏ. Click vòng chọn chỉ đổi tập batch. Ctrl/Shift do ExtendedSelection đảm nhiệm. Chuyển filter giữ ID của ảnh bị ẩn để phục hồi khi nó hiện lại; thanh batch và hành động batch thao tác các index đang được chọn trong view hiện tại. Đổi nguồn loại ID không còn thuộc model. Escape ở lưới bỏ chọn; Delete bị chặn, không xóa ảnh.

Lưu quyết định phải atomic với revision và snapshot. Khi thất bại, thông báo lỗi lưu và giữ ảnh trên màn hình ở trạng thái trước. Batch được ghi như một thao tác Undo. Undo/Redo của review không phải hoàn tác một giao dịch COPY, ghép mặt hay xóa lịch sử.

**Nguồn/kiểm thử:** [review_filters.py](../src/otis_culling/desktop/review_filters.py), [review_order.py](../src/otis_culling/desktop/review_order.py), [app.py: _commit_review](../src/otis_culling/app.py), [test_photo_card_selection_focus_contract.py](../tests/ui/test_photo_card_selection_focus_contract.py), [test_batch_atomic_selection.py](../tests/ui/test_batch_atomic_selection.py), [test_transactional_review_settings.py](../tests/ui/test_transactional_review_settings.py).

## 8. Luồng 4 — Đại diện, ảnh dư và ngoại lệ lựa chọn tay

Đối với nhóm v3, nút Nhóm trùng mở SceneReviewDialog. Có thể chọn toàn cảnh hoặc riêng một set, chọn tấm trái và tấm phải, người cần so và vùng Toàn ảnh/Thân/Mặt/Tay trái/Tay phải. Crop từ file gốc chỉ dùng sau xác minh nguồn, có generation cho kết quả bất đồng bộ. Chưa đo được vùng tương ứng phải báo thiếu vùng; không dùng một crop cố định ở tâm ảnh.

**“Chọn tấm này”** nghĩa chọn ảnh trái làm đại diện của bộ đã xác nhận. Cùng cảnh nhưng chưa có set không được dùng như bằng chứng trùng. Tấm đã là đại diện và không có ngoại lệ nhiều tấm giữ không cần cho chọn lại. Nguồn không còn giao được phải chặn. Nếu đổi đại diện độc quyền sẽ đụng ảnh đang bảo vệ cho ghép, yêu cầu kiểm kế hoạch ghép trước.

Không viết quy tắc chung “override luôn thắng mọi thứ”. Bản hiện tại có **single_clean_pick**: một bộ sạch chỉ có một đại diện hiệu lực. Một ảnh dư có override=True cũ vẫn có thể bị disposition trả reject và `visible_override` ẩn nhãn giữ tay của nó. Khi người dùng Giữ tấm khác trong bộ này, `_record_review` chuyển lựa chọn giữ trước đó thành bỏ và tạo thay đổi liên quan trong cùng giao dịch. Kiểm thử hiện hữu tạo cả hai tấm override=True rồi vẫn đòi một keep/một reject; chọn tấm còn lại làm hai ảnh đổi trạng thái và Undo khôi phục.

Ở nhóm không có single_clean_pick, nhiều giữ tay có thể dẫn đến ngoại lệ MULTIPLE_KEPT; chọn đại diện độc quyền xử lý các lựa chọn này theo rule, không âm thầm bỏ tất cả ảnh khác trong cảnh. Ảnh nền/ảnh cho mặt đang bảo vệ còn được xử lý riêng. Đây là điểm phải phối hợp với logic trong tài liệu 04, không chỉ sửa giao diện.

**Nguồn:** [core.py: _clean_spare, visible_override, policy_disposition](../src/otis_culling/core.py), [app.py: _record_review, choose_representative](../src/otis_culling/app.py), [culling/scenes.py](../src/otis_culling/culling/scenes.py).  
**Kiểm thử:** [test_review_evidence_rc2.py: test_clean_set_selects_one_and_filters_retain_the_link](../tests/ui/test_review_evidence_rc2.py), [test_v3_representative.py](../tests/ui/test_v3_representative.py), [test_033_representative_source.py](../tests/ui/test_033_representative_source.py).

## 9. Luồng 5 — Xem chi tiết, so hai ảnh và giải thích

Mở ảnh bằng double-click, nút phóng, Enter hoặc Xem chi tiết từ Xem lớn. Hộp chi tiết có ảnh hiện hành bên trái và peer liên quan bên phải nếu có. Nút **Giữ ảnh bên trái/Bỏ ảnh bên trái** chỉ tác động asset của ảnh trái. Tên tệp mục tiêu đi kèm dưới chân và accessible name. ID được chụp tại sự kiện pressed để một cập nhật model giữa mouse-down/mouse-up không chuyển quyết định sang ảnh khác.

Peer được chọn theo liên kết có bằng chứng: ưu tiên đại diện của set, ảnh mắt thay thế đúng người, witness cho mặt khuất, thành viên cùng set của đại diện, base/donor ghép được gán, rồi peer đã lưu. Không lấy ảnh kế tiếp theo thứ tự tên tệp làm peer mặc định.

Mặc định xem ảnh vừa khung, so hai ảnh bật nếu có peer, phần phép đo thu gọn. Xem chi tiết hoặc bấm badge mới mở phần giải thích và ROI. Tóm tắt ngắn trả lời vì sao giữ/bỏ hoặc đặt câu hỏi cần người duyệt. Các dòng chi tiết thể hiện chính sách hiệu lực, tên/mode/version của gu, quy tắc thắng hoặc bị ưu tiên bởi quy tắc khác, bằng chứng thiếu, quan hệ và số đo có sẵn.

Với BLUR/EYES_CLOSED có `subject_regions`, chỉ khoanh người thực sự gây quyết định. Khi nhắm mắt có tọa độ mắt hợp lệ, chọn vùng mắt của đúng chủ thể. Không suy ROI từ tên lỗi; không dựng mắt giả cho ảnh trùng. Nếu nguồn đổi hoặc chưa xác minh, bỏ pixel/ROI cũ khỏi viewer và báo cần phân tích lại. “100%” là 100% của preview giới hạn, không phải cam kết hiển thị toàn bộ pixel RAW/JPEG gốc.

**Nguồn/kiểm thử:** [detail_dialog.py](../src/otis_culling/desktop/detail_dialog.py), [detail_decision.py](../src/otis_culling/desktop/detail_decision.py), [test_detail_compare033.py](../tests/ui/test_detail_compare033.py), [test_detail_navigation_zoom.py](../tests/ui/test_detail_navigation_zoom.py), [test_detail_outside_click.py](../tests/ui/test_detail_outside_click.py).

## 10. Luồng 6 — Cài đặt, gu và phạm vi áp dụng

### 10.1 Cấu hình hiệu lực

Các giá trị cơ sở dùng cho giao diện cổ điển: mờ 67, mắt 67, tương tự 50; quota PERCENT 30% hoặc COUNT 3; EAR tối thiểu 0,13; góc nghiêng 10° nhưng kiểm nghiêng tắt; cảnh báo tối tắt; scan thư mục con bật; transfer target KEEP; mẫu tên đạt `{tên gốc} da loc`, lỗi `{tên gốc} loi`.

Gu cá nhân **tắt mặc định khi chưa opt-in**. Trong trạng thái tắt, `ProfileController.configure_run` lấy factory automatic, đặt tên “Lọc tiêu chuẩn”, tắt learn_preferences và studio_pitch cho lần chạy. Do đó giá trị lưu “less_review” trong lựa chọn profile không đủ chứng minh lần chạy mặc định dùng Ít duyệt. Khi bật “Lọc theo gu cá nhân”, profile/mode đã chọn mới được snapshot vào lần phân tích. Mode có Thận trọng, Ít duyệt và Tự động. Các luật khác nhau theo mode; xem bảng thuật toán ở tài liệu 04. “Tự động” vẫn phải qua gate chủ thể hợp lệ và bằng chứng hỗ trợ mới tự bỏ vì mắt/mờ; UNKNOWN hoặc thiếu phép đo có thể fallback giữ, không mặc nhiên luôn vào Cần duyệt.

**Nguồn:** [core.py: CullingSettings](../src/otis_culling/core.py), [otis_profiles.py: PARAMS, factory_snapshot](../src/otis_culling/otis_profiles.py), [profile_editor.py: configure_run](../src/otis_culling/desktop/profile_editor.py); [test_review_evidence_rc2.py: test_saved_profile_is_only_used_after_opt_in](../tests/ui/test_review_evidence_rc2.py).

### 10.2 Ba loại chỉnh sửa không được trộn

| Thao tác | Phạm vi tác động |
|---|---|
| Cài đặt lọc… trên bản hiện tại | Form cổ điển, nút cuối đổi thành “Lưu cho lần quét sau”; chỉnh thông số lọc không tự chấm lại phiên đang xem |
| Lưu gu / Lưu cho lần quét sau trong ProfileEditor | Lưu hồ sơ và/hoặc chọn mặc định cho lần chạy; không âm thầm đổi snapshot cũ |
| Thử trên phiên đang xem → Áp dụng cho phiên này | Kiểm evidence hiện thời, hiển thị tác động rồi commit quyết định và run settings của đúng phiên |
| Các tùy chọn output trong form cổ điển | Có thể dùng cho transfer ở phiên đang mở; không thay các phép đo đã lưu |
| Cài đặt chung | View, cỡ ô, nền và cỡ chữ/padding áp dụng/persist theo handler riêng; không làm thay đổi quyết định ảnh |

Thử profile tạo bản nháp độc lập, kiểm source/model/evidence, báo số ảnh đổi nhóm, danh sách sắp tự bỏ và ảnh cần phân tích lại. Chỉ “Áp dụng cho phiên này” mới commit. Nếu run đổi, source được relink hoặc revision thay trong lúc thử, không dùng kết quả cũ. Đóng/Hủy form không đồng nghĩa lưu.

Gu studio có các màn Có thể giữ, So cặp và xếp hạng, Sửa nhãn mắt. Các gợi ý rescue/ranking cần người xác nhận, không tự chuyển ảnh trong gallery chỉ vì bảng hiển thị một điểm ưu tiên. Riêng ngưỡng cúi đầu `studio_pitch_deg` đã học có đường áp dụng vào lần phân tích sau qua `for_new_analysis` khi đủ điều kiện; hàm này không học hoặc thay EAR/Blink. Không nên gộp tất cả thành “chỉ thống kê” như tài liệu đời cũ. “Quên hồ sơ gu trên máy” có xác nhận riêng, khác Undo quyết định ảnh.

**Nguồn/kiểm thử:** [profile_editor.py: classic_settings, preview](../src/otis_culling/desktop/profile_editor.py), [studio_preferences.py](../src/otis_culling/desktop/studio_preferences.py), [preferences_dialog.py](../src/otis_culling/desktop/preferences_dialog.py), [test_profile_editor032.py](../tests/ui/test_profile_editor032.py), [test_v3_studio_preferences_dialog.py](../tests/ui/test_v3_studio_preferences_dialog.py).

## 11. Luồng 7 — Người trong cảnh và bàn giao ghép mặt

Trong chi tiết v3, Người và góc máy mở các điều khiển ý đồ cảnh, vai trò chủ thể, ghi nhận vật che và chấp nhận góc nghiêng. Các vai trò chỉ lan sang ảnh đã đối sánh người đủ chắc; trường hợp chưa chắc chỉ áp dụng vị trí hiện tại. Không tự hiểu người nền là lỗi ảnh. Lưu cần phiên đã chốt, source chưa stale và revision các thành viên không đổi. Cảnh PROVISIONAL chưa cho áp dụng.

Nhóm cần ghép ở heading đếm các plan đang dùng được trên toàn album, không chỉ tab đang xem. Menu Nhóm để ghép mặt… có thể mở các cảnh hoặc vùng chọn phù hợp. Người dùng chọn ảnh nền, mặt cần thay, ảnh cho mặt, mặt lấy từ ảnh cho; xem crop; ghim cặp, gỡ danh sách, hoàn tác ghép hoặc xuất cho retouch. Nếu khóa Bỏ ảnh nền/ảnh cho, plan có thể tạm dừng. Không cho đếm một plan thiếu mặt hoặc donor không hợp lệ như một nhóm sẵn sàng.

Xuất retouch là một gói bàn giao danh sách nguồn và crop theo kế hoạch đã kiểm tra. Không quảng bá thành thuật toán ghép ảnh tự động, chỉnh da, viết PSD hay bộ xuất album. Việc sửa pixel thật nằm ngoài chức năng này.

**Nguồn:** [subject_controls.py: open_scene_editor](../src/otis_culling/desktop/subject_controls.py), [desktop/merge_review.py: active_groups, MergeDialog](../src/otis_culling/desktop/merge_review.py), [culling/merge_review.py](../src/otis_culling/culling/merge_review.py).

## 12. Luồng 8 — Lịch sử, mở lại và khôi phục nguồn

Sidebar có card phiên mới nhất và Xem tất cả phiên đã lọc. Mở lại dùng snapshot quyết định/cấu hình đã lưu, sau đó nạp thumbnail qua worker xác minh. Không tự chạy lại toàn bộ engine và gọi kết quả mới là lịch sử. Snapshot rất cũ không có dữ liệu ảnh có đường fallback riêng; phải báo là phiên cũ và cần quét/phân tích.

Nếu file đã đổi, lịch sử giữ quyết định/xếp hạng đã lưu nhưng xóa thumbnail và vùng mặt không còn ràng buộc. UI gắn stale, báo số ảnh cần cập nhật; transfer của nhóm mục tiêu có ảnh stale bị khóa. Nguồn thiếu yêu cầu nối lại. Khi cả JPG và RAW thiếu, phải chọn đủ các thay thế trước khi relink commit; hủy giữa chừng không được cập nhật một nửa.

Bỏ khỏi lịch sử hỏi xác nhận và chỉ bỏ mục phiên; không xóa ảnh nguồn. Gộp/tách nhiều nguồn trong lịch sử hiển thị các phiên, mode, vị trí dự kiến và conflict. Nó tạo một kế hoạch xem xét, không tự di chuyển thư mục.

**Nguồn/kiểm thử:** [app.py: reopen_history_entry, _history_stale](../src/otis_culling/app.py), [history_dialog.py](../src/otis_culling/desktop/history_dialog.py), [test_history_relink_gui.py](../tests/ui/test_history_relink_gui.py), [test_history_evidence_freshness.py](../tests/ui/test_history_evidence_freshness.py), [test_history_snapshot_reopen.py](../tests/ui/test_history_snapshot_reopen.py).

## 13. Luồng 9 — COPY, phục hồi và xử lý lỗi

Nút Chuyển ảnh đạt/lỗi · N bật khi phiên đã lưu, không còn worker đang hoạt động, có ít nhất một ảnh đúng target và target không có nguồn stale. Target xuất lấy theo record_outcome của **toàn phiên**, không phải các ảnh đang thấy trong tab hay tập selection batch.

Hộp chuyển gồm bước Thiết lập và Xác nhận. Chọn nhóm ảnh, COPY, thư mục cha và tên thư mục mới; có danh sách ảnh logic trước khi kiểm tra. Tiếp tục dựng plan chứa các tệp vật lý và companion, nguồn → đích, bytes, SHA-256. Thay mode, target, tên hoặc đích làm plan mất hiệu lực, cần tạo lại.

Xác nhận COPY có hộp hỏi mặc định No. Mỗi plan ràng buộc run ID, asset ID, revision, group, outcome và fingerprint đầy đủ của họ tệp; phải kiểm cả trước và sau hộp xác nhận để tránh thay quyết định trong khoảng chờ. Không đủ fingerprint, đổi source hoặc đổi family thì yêu cầu phân tích lại. Sau commit thành công mới bật Mở thư mục đích. Copy lỗi một phần phải giữ trạng thái/journal có thể xem xét, không báo toàn bộ thành công.

Trong khi CopyWorker đang thực thi, Hủy bị vô hiệu hóa, reject không đóng và closeEvent bị chặn. Bản hiện tại không có nút hủy COPY hợp tác ở giữa file; đóng cửa sổ chính phải chờ worker kết thúc. Không đưa lời hứa “Cancel chuyển tệp ở mọi thời điểm” từ PRD cũ vào bản tái tạo.

Khôi phục mọi giao dịch… chỉ hiện khi inventory có trạng thái phục hồi phù hợp. Trả ảnh đạt về chỗ cũ giới hạn giao dịch theo nguồn phiên; khôi phục tổng quát không cần đã phân tích ảnh. Người dùng vẫn phải xem plan và xác nhận resume/rollback. Xung đột cần người xử lý, không tự ghi đè để “sửa nhanh”.

Kiểm tra lỗi và Lưu báo cáo lỗi mở chẩn đoán của source/worker/phiên. Báo cáo JSON/CSV được redacted qua DiagnosticService. Thử lại chỉ bật khi có callback hợp lệ. Đây là lỗi có trạng thái và lối xử lý; không chỉ một QMessageBox rồi quên việc còn dang dở.

**Nguồn/kiểm thử:** [otis_actions.py: can_transfer, _refresh_gates](../src/otis_culling/desktop/otis_actions.py), [transfer_dialog.py: bind_decisions, confirm_copy, closeEvent](../src/otis_culling/desktop/transfer_dialog.py), [test_transfer_and_trace_hooks.py](../tests/ui/test_transfer_and_trace_hooks.py), [test_transfer_close_lifecycle.py](../tests/ui/test_transfer_close_lifecycle.py), [test_transfer_recovery_workflow.py](../tests/ui/test_transfer_recovery_workflow.py).

## 14. Hợp đồng chuyển trạng thái tối thiểu

```mermaid
stateDiagram-v2
    [*] --> ChonNguon
    ChonNguon --> DangPhanTich: Phân tích / chốt nguồn và gu
    DangPhanTich --> TamDung: Tạm dừng
    TamDung --> DangPhanTich: Tiếp tục
    DangPhanTich --> ChoThuLai: Dừng hoặc lỗi
    ChoThuLai --> DangPhanTich: Retry / kiểm checkpoint
    DangPhanTich --> DangLuu: Kết quả cuối
    DangLuu --> ChoThuLai: Lưu thất bại
    DangLuu --> DaLuu: Commit snapshot
    DaLuu --> DaLuu: Review / Undo / đổi filter
    DaLuu --> KeHoachCopy: Chuyển và kiểm nguồn
    KeHoachCopy --> DangCopy: Xác nhận
    DangCopy --> DaLuu: Kết quả / journal
    DaLuu --> ChonNguon: Quay lại
```

Sơ đồ là trạng thái nghiệp vụ để tái tạo, không phải tên enum nguyên văn. Duyệt sớm là một view của DangPhanTich, không tạo một phiên DaLuu. Lựa chọn gốc cho lần chạy sau là trạng thái riêng, không thay input worker đang hoạt động.

| Điều kiện | Hành vi phải giữ |
|---|---|
| Chỉ chọn nguồn | Không scan, không xóa kết quả đang mở, Phân tích gate theo nguồn đủ và idle |
| Worker còn chạy | Không start thêm analysis; có thể gửi yêu cầu pause/stop phù hợp |
| Snapshot chưa commit | Không transfer, không giả completed |
| Giao dịch review lỗi | Không đổi quyết định hiển thị |
| Filter làm ảnh hiện hành biến mất | Giữ anchor theo ID khi phù hợp, cập nhật viewer đúng tập; không áp dụng click cho hàng mới |
| Nguồn/model/evidence cũ | Không vẽ ROI cũ lên pixel mới, không transfer target stale |
| Copy đang thực thi | Chờ kết thúc worker trước đóng; không hứa cancel tức thời |
| Đóng app khi worker tồn tại | Yêu cầu ngắt các worker có hỗ trợ, poll idle rồi đóng; không giải phóng QThread khi còn chạy |

## 15. Tài liệu cũ và điều gì đã được thay thế

Trước khi có bộ đặc tả này, dự án từng có hồ sơ thiết kế sản phẩm, bản mô phỏng giao diện bằng HTML và nhiều biên bản QA theo từng mốc. Các hồ sơ đó không còn nằm trong repository. Chúng có giá trị về ý định, nguồn gốc nhãn và ảnh tham chiếu, nhưng không vượt qua mã nguồn hiện tại. Bảng dưới ghi những mô tả cũ dễ gây hiểu nhầm nếu ai đó còn giữ bản sao.

| Mô tả cũ dễ gây hiểu nhầm | Kết luận bản hiện tại cần dùng |
|---|---|
| Chọn thư mục là quét preview ngay | Workflow 3 chọn trước, bấm Phân tích mới chạy |
| Tất cả/Lỗi/Đạt là ba tab chính | Bản hiện tại giấu Tất cả; sau refresh là Đạt/Duyệt/Lỗi |
| Mọi chỉnh tay luôn thắng mọi chính sách | Có guard trạng thái nguồn và ngoại lệ single_clean_pick |
| Quota 30% là logic duy nhất của mọi nhóm | Bản hiện tại còn cảnh, set, khoảnh khắc và representative; quota kiểu cũ không mô tả hết |
| Cài đặt Xong tự reclassify phiên | Form cổ điển hiện tại lưu cho lần quét sau; áp dụng hiện tại qua preview profile |
| MOVE mặc định nên MOVE dùng được | Giá trị UI tồn tại nhưng đường sản phẩm khóa MOVE |
| COPY/MOVE bấm được trong HTML là đã triển khai | HTML chỉ mô phỏng, không thay tệp; native có gate riêng |
| Màu lỗi quyết định mọi viền card | Badge/ROI có thứ tự màu; viền ngoài theo quyết định/chọn/focus |
| API/Album/Calendar hiện trên Settings nên hoạt động | Native vô hiệu hóa các phần chưa tích hợp |

## 16. Kịch bản nghiệm thu cho AI tiếp quản

Đây là các yêu cầu nghiệm thu rút từ mã và kiểm thử, không phải báo cáo đã chạy lại:

1. Dựng đúng workflow 3; chọn một hoặc hai gốc; chưa bấm Phân tích thì không đọc hàng loạt ảnh. Đổi nguồn chọn trong lúc chạy không đổi nguồn của run.
2. Cho kết quả streaming đến muộn sau Stop/đổi generation; không hồi sinh phiên cũ hoặc bật transfer. Mô phỏng lỗi lưu snapshot; không vượt 99%.
3. Tạo ảnh đa dấu hiệu và kết quả technical/source; kiểm đếm riêng ảnh, primary reason và tag. Tag count 0 vẫn còn đúng vị trí combo sau reset.
4. Review một ảnh và một batch, có trường hợp DB lỗi; kiểm trạng thái trước/sau, scope Undo và selection qua filter.
5. Kiểm bộ single_clean_pick, chọn tấm khác và Undo: đại diện, caption, hai outcome và số tab phải nhất quán.
6. So hai ảnh từ hai tab khác nhau; bấm Giữ/Bỏ chỉ đổi ảnh trái. Chuyển ảnh trong lúc đọc peer hoặc source bị thay không dùng lại pixel/ROI cũ.
7. Đóng chi tiết bằng X/Escape/click nền; không làm click xuyên vào album; phục hồi focus và vị trí cuộn.
8. Thử gu rồi Hủy: không sửa phiên. Áp dụng lúc revision/source đổi: chặn. Tắt gu cá nhân: lần chạy mới dùng Lọc tiêu chuẩn.
9. Mở lịch sử với thiếu một hoặc hai gốc, hủy relink giữa chừng, thay nội dung tệp; snapshot không bị viết sai.
10. Preview COPY, đổi quyết định/đích/source trước xác nhận: plan cũ không commit. MOVE vẫn khóa. Mở thư mục chỉ sau kết quả được kiểm chứng.
11. Các hàng Settings chưa tích hợp phải disabled và có lý do; không hiển thị thông báo kết nối/xuất album thành công.
12. Đối chiếu cả giao diện và dữ liệu: ảnh đúng nhưng count sai, hoặc count đúng nhưng target thao tác sai đều chưa đạt parity.

Bằng chứng test nền tảng nằm trong các đường dẫn đã gắn từng mục. Kết quả chạy cụ thể, phạm vi fixture tổng hợp/ảnh thật và hash build được ghi ở tài liệu 05 và trong `dist/<candidate>/build-report.json` cho mỗi DEV build được yêu cầu; các báo cáo dist/release cũ là bằng chứng lịch sử.


## Bổ sung 24/12/2026 · Nhánh thử nghiệm V3

Gu mặc định mới dùng Keep Budget v9, mục tiêu mềm 25–30% toàn album. Tắt mục tiêu để chọn theo nội dung. Cả hai giữ bước lọc trùng. Không kéo ảnh cùng khoảnh khắc từ Dự phòng lên chỉ để bù. Không hạ ảnh duy nhất, ghim tay hoặc nguồn ghép theo tỷ lệ. Có thể thiếu hoặc vượt khoảng. Chế độ Fit chính xác cũ vẫn tách riêng. Định nghĩa Dự phòng và COPY không đổi. Đây là hành vi của nhánh review, chưa nghiệm thu phát hành.
