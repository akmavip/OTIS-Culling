# 06 — Lộ trình phiên bản tiếp theo: phát hành, chất lượng tự động và bảo toàn dữ liệu

**Trạng thái:** YÊU CẦU SẢN PHẨM ĐÃ CHỐT, **CHƯA TRIỂN KHAI**. Không có mục nào dưới đây là tính năng của bản phát hành đầu tiên.  
**Quan hệ với tài liệu khác:** SPEC 01–05 mô tả hành vi hiện có của OTIS_CULLING; tài liệu này mô tả đích của phiên bản kế tiếp. Mọi khác biệt so với hiện tại phải được ghi lại và kiểm thử bằng thay đổi riêng, không sửa ngầm baseline (workflow 3).

## 1. Mục tiêu sản phẩm (acceptance contract)

- Người dùng chọn folder ảnh buổi chụp và chạy mặc định **Lọc tiêu chuẩn**, không cần kiểm lại ảnh Đạt. App hiển thị ba kết quả Đạt / Duyệt / Lỗi và tag có ý nghĩa chứng cứ, không phải suy đoán.
- **Đạt: mục tiêu nghiệp vụ 100% ảnh đạt chất lượng và không có ảnh dư thay thế được trong nhóm.** Đây là mục tiêu chất lượng tuyệt đối người dùng mong muốn, KHÔNG phải một lời bảo đảm toán học cho mọi ảnh chưa từng gặp. Release phải có **0 ảnh Đạt sai** trên bộ kiểm thử độc lập đã gán nhãn và xác minh thủ công; có audit report, testcase, vùng lỗi, môi trường/model hash. Nếu thấy lỗi trên ảnh Đạt thì BLOCK phát hành.
- **Duyệt: mục tiêu 5–10% số ảnh đầu vào, trần chấp nhận <= 10% cho buổi 2.000–3.000 ảnh** (tối đa 200/300 theo N tương ứng; khuyến khích thấp hơn 5%, không cố tình làm tăng review). Không đạt đồng thời ràng buộc 0 sai ở Đạt và <=10% Duyệt phải báo không đạt nghiệm thu, KHÔNG lén chuyển ảnh chưa rõ từ Duyệt sang Đạt/Lỗi để vừa chỉ tiêu.
- **Lỗi: bảo toàn cấu trúc tab, cơ chế quyết định, khả năng hoàn tác, tag và COPY theo contract hiện tại;** thay đổi thuật toán ảnh tốt hơn có thể khiến số ảnh thực tế thay đổi, nhưng không tự ý tái định nghĩa Lỗi, tự xóa ảnh nguồn hoặc mở MOVE production.
- Không học ngầm hoặc thay ngưỡng của gu cá nhân; Lọc tiêu chuẩn phải dùng snapshot/version ổn định và tái lập được.

## 2. Kịch bản khách hàng và cấu hình máy đích

- PC hiện kết nối chỉ dùng DEVELOPMENT / QA; không coi đây là cấu hình đại diện cho máy khách hàng.
- Máy khách hàng cấu hình cao tham chiếu: Windows x64, **RAM 64 GB và card đồ họa VRAM 12 GB**. Không mặc định card 12 GB là NVIDIA; xác nhận hãng/driver/provider. GPU acceleration là yêu cầu khai thác khi tương thích và có kiểm thử tương đương CPU, không được trả kết quả giả nếu GPU không tương thích.
- Một album thực khoảng **2.000–3.000 ảnh**. Ảnh gốc từ máy ảnh cao cấp có thể có JPG **64 MB/tệp hoặc lớn hơn**. Tệp 64 MB nén không nói lên kích thước pixel; decoder phải kiểm tra resolution thực, chống OOM và tách thumbnail/ROI/source-quality pass.
- **Giữ nguyên phạm vi format của source hiện tại, không mở rộng trong giai đoạn này:** JPG/JPEG, RAW CR2/CR3/NEF/ARW/DNG/RAF, PNG/WEBP/BMP/TIF/TIFF; XMP chỉ là companion; tuân theo pairing/fingerprint/RAW restrictions từ SPEC/03–04. Bộ test đang có chủ yếu JPG; chưa được tự xác nhận RAW/format khác đạt chuẩn chỉ vì nhận extension.
- Tất cả thao tác scan/filter/review gốc là read-only, kể cả source nằm trên HDD, USB hay network share. Bảo toàn EXIF, ICC, orientation, RAW+XMP family và path Unicode. Chống path traversal, symlink/reparse không được phép, file thay trong lúc chạy và đầu vào corrupt.
- Đo benchmark cold/warm trên album thật, bao gồm peak RAM, GPU VRAM, page file, throughput ảnh/phút, thời gian startup/scan/inference/grouping/finish; không đặt SLA thời gian tuyệt đối trước đo baseline và máy chuẩn.

## 3. Phát hành chỉ giao một file EXE CÀI ĐẶT

- **Deliverable đối ngoại duy nhất là bộ cài OTIS_CULLING_Setup.exe** (self-contained/offline installer ưu tiên). Người dùng double click một EXE để cài ứng dụng, các binary PySide6/native/runtime và model cần cho tất cả tính năng công khai được cài vào đúng vị trí trên máy.
- Sau khi cài, Windows có shortcut/Uninstall và ứng dụng OTIS_CULLING; người dùng không chạy CMD và không đặt environment variables. Không phụ thuộc tên máy, user profile, ký tự ổ đĩa hay thư mục nguồn khi build. (Bản phát hành đầu tiên đã bỏ mọi đường dẫn tuyệt đối: model được tìm trong thư mục `models` cạnh EXE.)
- **Một EXE installer không đồng nghĩa ứng dụng chỉ có đúng một file sau cài.** Installer được phép giải nén các ONNX/task/manifest/runtime vào install directory hoặc ProgramData theo version; tất cả phải được kiểm integrity, digest, license và dependency consistency trước khi sử dụng. Dữ liệu phiên và cache ở LOCALAPPDATA, không dưới Program Files hoặc thư mục ảnh khách.
- EXE phải đóng gói đủ tài nguyên đã xác minh cho các chức năng đang bật. Tải riêng model cần quyết định sản phẩm và kiểm tra giấy phép.
- Tạo manifest release: version, Git SHA, build toolchain, file SHA-256, model SHA-256, dependency/VC runtime checks, provenance/licenses; kiểm chữ ký Authenticode nếu có chứng thư. Không quảng cáo đã ký nếu chưa ký.
- Phải test fresh-install và offline on clean Windows 10/11 x64, đường dẫn Unicode, user không có admin nếu installer cho phép, card GPU tương thích và CPU-only fallback; uninstall/repair giữ hoặc xóa cache theo lựa chọn rõ ràng.
- Mã nguồn và bộ SPEC được lưu riêng dạng **source archive versioned** phục vụ bàn giao/bảo trì, kèm Git history/commit log, SHA manifest, test evidence và tài liệu build. **Không nhúng source, Git, test, secrets, QA datasets hoặc model không có quyền phân phối vào installer khách hàng.**

## 4. Ràng buộc 3 tầng phát triển (không làm mỗi threshold đơn lẻ)

### Tầng A — Model readiness và evidence

1. Mở app phải preflight các model bắt buộc từ đường dẫn tương đối install root, kiểm existence/size/SHA-256/contract preprocessing, thử inference nhỏ và hiển thị trạng thái READY/DEGRADED/BLOCKED. Không tự báo thành công khi thiếu Blink/YuNet/Pose/Hand/DINO.
2. Detect người/đầu/mặt dùng đa đường: body/pose => localization face fallback kể cả khi MediaPipe đã thấy vài mặt; nhận diện đầu nhìn lưng với trạng thái riêng, không gán nhắm mắt/không thấy mặt bừa. Các threshold face/pose và NMS phải là candidate pilot có benchmark, không được giả accuracy.
3. Đối với mặt quan trọng: đo 2 mắt EAR + Blink raw bilateral + nguồn high-res ROI; lưu inference status và provenance, không biến BLINK_UNAVAILABLE thành mắt mở; đo blur vùng chủ thể, motion blur và glare vùng quan trọng, không chỉ toàn ảnh.
4. Cấu trúc evidence versioned (model hashes, ROI normalized, confidence calibrated, no_measurement_reason) giữ phân biệt OBSERVED / INFERRED / UNAVAILABLE. Không tạo ROI mặt giả nếu không có chứng cứ.

### Tầng B — Gom nhóm, duplicate confirmation, representative ranking

1. Candidate retrieval rẻ trên toàn album: thời gian/EXIF, multiscale pHash/color, DINO embedding; chống bỏ sót crop/zoom/đổi ánh sáng. Threshold hash chỉ tạo ứng viên, không tự loại.
2. Confirm cặp bằng ảnh gốc và crop/ROI có tương ứng hình học (SIFT/ORB+RANSAC hoặc thuật toán được benchmark), kiểm body/hand/face/mouth/scene detail và RAW companion. Không suy A~C chỉ từ A~B, B~C; complete-link/graph validation có giới hạn chi phí.
3. Phân biệt DUPLICATE (thay thế chắc), MOMENT (cùng khoảnh khắc có thể chọn đại diện), VARIANT_VALUE (khác biệt đáng giữ) và AMBIGUOUS (cần duyệt). Tags 'Trùng' và 'Cùng khoảnh khắc' phải đếm đúng semantics, không đếm M-set là confirmed duplicate.
4. Trong set tương đương chỉ 1 đại diện mặc định. Rank theo **hard veto mắt nhắm/mờ/lóa nghiêm trọng trước**, rồi nét vùng người, mở mắt, biểu cảm cười, pose và bố cục. Với ảnh không người, rank chi tiết/điểm sáng theo vùng trọng tâm. Chọn DSC01225 thay DSC01224 là golden case.
5. Single clean pick/override/Undo/merge protection hiện có là invariant phải giữ. Không tự quyết định cặp gần hòa nếu confidence hiệu chuẩn chưa đủ.

### Tầng C — Policy/disposition, tags và UX

1. Trạng thái phân biệt CLEAR_PASS (Đạt), CLEAR_REJECT (Lỗi theo policy hiện hành), NEEDS_REVIEW (Duyệt), BLOCKED/TECHNICAL (bộ đo hỏng hoặc source stale) và giải thích được; không dùng fail-open để đưa chủ thể chưa đo vào Đạt.
2. Điều kiện Đạt đòi chất lượng chủ thể đạt, không có lỗi xác nhận, không có cặp trùng chưa được xử lý có rủi ro; ảnh không người, bố cục nghệ thuật, người quay lưng có policy riêng. Không yêu cầu vô lý mọi ảnh phải có mặt.
3. Không ép tỷ lệ Duyệt bằng cách tự hạ mức chắc chắn; nếu >10%, QA báo fail với danh sách nguyên nhân/model coverage và tiếp tục cải thiện model/ranker. Quyết định khách hàng không được giả định đã tự review.
4. UI ẩn khỏi thumbnail (chỉ ẩn display) các tag NO_ISSUE, NO_CONFIRMED_DEFECT, FACE_NOT_VISIBLE; engine và detail vẫn giữ. Các tag tích cực có thể hiển thị nếu có bằng chứng; tag VARIANT phải gắn peer/so vùng rõ. Cặp 'Cùng ảnh/cảnh cần so' phải thành review group, không mặc nhiên cả hai Đạt.
5. Modal Duyệt: Giữ/Bỏ => atomic commit => cập nhật peer và undo => tự chuyển nhóm/ảnh review kế tiếp, không đóng dialog; mục tiêu chuyển <200 ms khi thumbnail đã cache.

## 5. Dataset, mục tiêu đo và release gate

- Baseline nghiêm trọng: album 844 JPG kết quả 682 Đạt/5 Duyệt/157 Lỗi; 517/682 Đạt NO_FACE; 212/212 face observations thiếu Blink scores; 38 ảnh REVIEW relation vẫn trong Đạt; 142 ảnh Đạt đếm chung tag Trùng/Cùng khoảnh khắc. Đây là baseline lỗi ghi nhận từ đợt QA trước khi phát hành, KHÔNG phải đáp án chuẩn.
- Labeled gold phải có ít nhất: toàn bộ 844 ảnh test (review theo lỗi/ảnh thiếu mặt), cặp trùng/crop/zoom, 2000–3000 ảnh hiện trường đa dạng chưa dùng tune, và một tập holdout độc lập. Gán nhãn theo PERSON/REGION/EYE/BLUR/GLARE/NEAR_DUP/BEST_PICK, có trạng thái UNCERTAIN do reviewer.
- 0 false accept quan sát được trên tập nghiệm thu có nhãn; mọi lỗi nghiêm trọng được phát hiện phải có testcase regression và blocking test. Báo cáo precision/recall/false keep/false reject/review rate/coverage theo genre, camera, ánh sáng, chủ thể. 0 lỗi quan sát KHÔNG chứng minh lỗi xác suất bằng 0 với ảnh chưa gặp; phải ghi giới hạn thống kê.
- Trần review <=10% trên album 2000–3000 thuộc tập nghiệm thu (không gộp sai để giảm review); mục tiêu 5–10% để giảm công người dùng. Khi 100%-Đạt và budget review xung đột, safety => báo FAIL/không phát hành và bổ sung evidence/dataset, không phát hành kết quả sai.
- Non-regression: 100% SHA256 ảnh nguồn trước/sau; không MOVE production; source IO read-only; COPY/family đúng; Undo/Redo, lịch sử, filters, crash/recovery, workflow 3 giữ. Test EXE cài sạch và UIA E2E thực trên Windows, không dùng unit mocks làm bằng chứng đã chạy EXE.
- Bản mới chỉ phát hành khi đủ report đính kèm: build_manifest, model_preflight, full pytest, UI E2E, QA accuracy, install smoke, large-JPG test, cold/warm benchmark, SHA baseline. Nếu thiếu một gate: NO RELEASE.

## 6. Tiến độ và giới hạn phê duyệt

- Tài liệu này là SPEC; việc lập bản thiết kế và cài tool development được phép trước; **không sửa engine/UX hoặc build candidate production trước khi chủ dự án duyệt implementation plan**.
- Mọi patch sau phê duyệt: one concern per commit, tests trước, code sau, reviewer check, commit SHA + pass/fail + artifact + unresolved risk trong nhật ký. Giữ nhánh baseline của bản phát hành đầu tiên bất biến, branch nâng cấp riêng; source, installer và model không được sao chép bí mật vào log.
- Phải hỗ trợ làm tiếp sau khi phiên làm việc bị gián đoạn bằng nhật ký thực thi lưu trong repository và Git log.

## 7. Quyền phân phối model và thực thi trên thiết bị đích

- Đưa BlinkCNN/DINO/CLIP/YuNet/PCA/Pose/Hand vào bộ cài phải đảm bảo dùng được.
- GPU ONNX Runtime provider chỉ chọn khi cài đủ DLL/driver và xác minh inference; CPU và GPU phải có kết quả policy tương đương trong tolerance. Lỗi VRAM => fallback có báo lý do, không tự tiếp tục với fake evidence.
- Thiết lập mặc định offline/private, không telemetry ảnh, không gửi ảnh/metadata lên cloud ngoài đồng ý rõ ràng của người dùng.
