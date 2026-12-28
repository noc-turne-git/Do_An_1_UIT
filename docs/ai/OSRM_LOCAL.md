# OSRM local — toàn bộ Việt Nam

Chạy từ thư mục gốc trên Windows (Docker Desktop Linux containers đang hoạt động):

```powershell
npm run routing:prepare
npm run routing:up
npm run routing:status
.\.venv\Scripts\python.exe -B scripts/check_osrm.py
```

Hoặc dùng `npm run routing:bootstrap` để chuẩn bị tuần tự, khởi động và kiểm tra trực tiếp
cả bốn endpoint. Script có khóa chống chạy trùng; nếu có container chuẩn bị còn chạy
từ phiên trước, nó chờ container đó hoàn tất rồi kiểm tra marker và tiếp tục các graph
còn lại, không dựng đồng thời hai lần trên cùng volume.

`prepare` tải bản đồ toàn Việt Nam từ Geofabrik, kiểm MD5 do nguồn cung cấp,
rồi dựng MLD lần lượt cho xe máy, ô tô, đi bộ và xe đạp. Không cắt vùng demo,
không đặt quota request, giới hạn CPU hoặc RAM cho container. OSRM vẫn chịu giới hạn
tài nguyên của Docker Desktop/máy; giới hạn kích thước Table/Route được đặt tới
giá trị số nguyên tối đa của API, không phải bảo đảm xử lý được mọi request trong RAM.
Client planning vẫn chia nhỏ ma trận để không tạo request khổng lồ.
Các server loopback không bị áp nhịp một request/giây dành cho server demo công cộng.

Image OSRM được cố định theo version/digest trong `compose.osrm.yaml`. Graph nằm
trong named volume Docker riêng cho từng phương tiện; source PBF trong
`docker/osrm/data/` được bỏ qua bởi Git. `--mmap` dùng file-backed memory cho server.
Không dùng chung graph ô tô để giả lập xe máy. Chuẩn bị xong có marker checksum;
chạy lại cùng source/profile sẽ bỏ qua graph đã hoàn tất. Khi source/profile đổi,
script yêu cầu dừng dịch vụ và chuẩn bị volume mới, không tự ghi đè graph đang dùng.

| Phương tiện | Backend URL | Frontend variable |
| --- | --- | --- |
| Ô tô | `OSRM_BASE_URL=http://127.0.0.1:5000` | `VITE_OSRM_BASE_URL` |
| Đi bộ | `OSRM_WALKING_BASE_URL=http://127.0.0.1:5001` | `VITE_OSRM_WALKING_BASE_URL` |
| Xe đạp | `OSRM_BICYCLE_BASE_URL=http://127.0.0.1:5002` | `VITE_OSRM_BICYCLE_BASE_URL` |
| Xe máy | `OSRM_MOTORBIKE_BASE_URL=http://127.0.0.1:5003` | `VITE_OSRM_MOTORBIKE_BASE_URL` |

Backend đọc `backend/.env`; Vite đọc `.env.local` ở gốc. Frontend dùng giá trị URL
cùng cột backend. Cần khởi động lại backend/Vite sau khi đổi environment. Máy chạy
trình duyệt và backend phải truy cập được các địa chỉ đã cấu hình; loopback dành cho
chạy local. Khi đưa lên server cần đổi sang địa chỉ phù hợp thay vì localhost của client.

## Profile xe máy

Profile local kế thừa handler driving của image đã cố định nhưng dựng graph riêng:
ưu tiên access/restriction `motorcycle`, kích thước xe nhỏ, bảng tốc độ riêng,
loại motorway/motorroad. Các tốc độ là tham số ước lượng phục vụ lập kế hoạch,
không phải dữ liệu giao thông trực tiếp hoặc xác nhận đầy đủ hạn chế hiện trường.
Không thay profile bằng cách đổi chuỗi `/driving` trên cùng graph ô tô.

## Fallback và geometry

Lỗi dịch vụ, timeout hoặc chặng chưa xác định có thể dùng ước lượng từ tọa độ,
có hệ số khoảng cách/tốc độ theo mode; lưu method=HAVERSINE. Kết quả được xác nhận
không có đường và tọa độ không hợp lệ vẫn được giữ là không đi được; không tạo
tuyến giả vượt chặng cấm. Nội dung hiển thị dùng từ ngữ tự nhiên thay tên thuật toán.

Nếu Table đã trả số liệu OSRM nhưng Route không tải được geometry, giữ nguyên
khoảng cách/thời gian OSRM và báo chưa tải được đường đi trên bản đồ. Không thay
số liệu bằng ước lượng chỉ để tạo một đường vẽ.

```powershell
npm run routing:stop
```

Lệnh stop giữ nguyên dữ liệu; lần up sau không cần dựng lại graph.

Nguồn: [OSRM](https://github.com/Project-OSRM/osrm-backend),
[Geofabrik Việt Nam](https://download.geofabrik.de/asia/vietnam.html).
Giữ attribution OpenStreetMap theo cách hiển thị hiện có trên bản đồ.
