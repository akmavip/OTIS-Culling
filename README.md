# OTIS CULLING

Ứng dụng Windows lọc ảnh cưới/sự kiện: chấm Đạt / Duyệt / Bỏ / Dự phòng rồi chép ảnh Đạt ra thư mục.

## Dùng ngay

1. Vào **Releases**, tải `OTIS_CULLING_v1.0.0_Windows.zip`.
2. Giải nén ra một thư mục bất kỳ (đường dẫn không cần tiếng Anh).
3. Chạy `OTIS_CULLING.exe`. Giữ thư mục `models` nằm cạnh file exe.

Windows 10/11 64-bit. Không cần cài Python. Nếu SmartScreen cảnh báo: **More info → Run anyway**.

## Build từ mã nguồn

1. Tải `OTIS-models-v1.0.0.zip` từ Releases, giải nén vào `models/`.
2. Chuẩn bị CPython 3.12.10 với các gói trong `requirements-windows-build.txt`.
3. Chạy `build.cmd`. EXE nằm trong `dist/`.

Chạy trực tiếp từ mã nguồn: `run_source.cmd`.
