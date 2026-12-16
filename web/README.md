# Wind Farm · React + Node.js

Dashboard chạy các mô hình XGBoost sản xuất cho cả bốn tab (10 phút, 1 giờ, 1 ngày, 1 tuần). Node.js phục vụ React, đọc mẫu Realtime từ Google Sheet SCADA mỗi 30 giây và đẩy kết quả qua SSE cho mọi trình duyệt. Mỗi lần khởi động web, export lịch sử từ logger cloud chỉ được tải một lần vào SQLite; các chu kỳ sau chỉ đọc Google Sheet. Một tiến trình Python duy trì model trong bộ nhớ và xử lý SQLite. Không có bước train khi khởi động web. Cách chọn và đánh giá mô hình: xem `README.md` ở thư mục gốc, mục *Production forecasting models*.

## Chạy trên máy hiện tại (WSL)

```bash
cd ~/projects/capacity_forecasting
source ~/.nvm/nvm.sh
cd web
npm ci
npm run build
PORT=8502 npm run start
```

Mở **http://localhost:8502**. Node tự chạy Python từ `../.venv/bin/python`; các thư viện trong `requirements.txt` phải có sẵn trong môi trường đó. Node 24 đã có trong NVM trên máy này. Vite yêu cầu Node tương thích theo [tài liệu chính thức](https://vite.dev/guide/).

Trong WSL NAT, thiết bị khác truy cập IP LAN của Windows vẫn cần portproxy/firewall cho đúng cổng và IP WSL hiện tại. Không dùng IP localhost của máy khác. Chạy cả Node và Python trong cùng WSL; không trộn Node Windows với môi trường Python Linux.

## Sửa giao diện

```bash
npm run dev
```

Vite tại http://localhost:5173, Node API tại 8502. Lệnh này chạy cả hai và dừng cùng nhau. Bản build dùng một cổng 8502 cho UI, API và SSE, không cần cấu hình CORS ở trình duyệt.

## Chức năng

- Tab 10m và 1h: XGBoost ngắn hạn dự báo sáu bước 10 phút (+10…+60 phút) từ 24 giờ công suất của cả 16 turbine và gió dự báo GFS/ECMWF theo giờ; tab 10m dùng bước +10 phút. Khi turbine đang ở công suất định mức (≥ 3.000 kW), dự báo giữ nguyên giá trị hiện tại. Tab 1d và 1w: XGBoost theo ngày dùng bản tin thời tiết dự báo GFS, ECMWF IFS và ICON; tab 1d là ngày kế tiếp, tab 1w là trung bình từng ngày trong 7 ngày tới. Dự báo ngày được hiệu chỉnh thích ứng khi 7 ngày gần nhất lệch hơn 25% so với thực tế. Mỗi dự báo có khoảng ~80% (vùng tô cam nhạt).
- Chỉ số đánh giá dưới biểu đồ: MAE, RMSE, sai lệch trung bình (dự báo − thực tế) và nMAE = MAE chia cho công suất lắp đặt (49,6 MW cho cả nhà máy, 3,1 MW cho một turbine), kèm số mốc trực tiếp/hồi cứu. Không dùng MAPE vì công suất gió thường gần 0 làm MAPE mất ổn định.
- Biểu đồ theo tab hiển thị công suất thực tế cùng dự báo đã lưu và dự báo tương lai; chọn toàn nhà máy hoặc từng turbine, tua lịch sử tối đa 7 ngày.
- Vòng so sánh ghép công suất theo đúng target timestamp; giữa vòng là `(dự báo − thực tế)/(dự báo + thực tế) × 100`. Tổng bằng 0 hoặc chưa có dự báo thì hiển thị dấu `—`.
- Tự ghi số đo và kết quả dự báo vào `logs/scada_history.sqlite3`, giữ 45 ngày. CSV tải về theo khoảng thời gian đang xem. Không phải bật lưu log ở từng trình duyệt.
- Mẫu Realtime chỉ được ghi khi mốc 10 phút mới hơn mốc cuối trong SQLite. Giá trị công suất SCADA được lưu nguyên gốc; giới hạn đầu vào của từng model được áp dụng khi suy luận.
- Lịch sử 2 giờ được chạy hồi cứu cho cả hai model khi khởi động nếu chưa có dự báo, dùng đúng dữ liệu có trước từng origin. Những điểm hồi cứu được gắn `replay` và phân biệt trên biểu đồ.
- Công suất số đo gốc được giữ để vẽ. Mô hình dùng đầu vào giới hạn 0–3100 kW. Không tự lấp mốc SCADA bị thiếu. Cần đủ lịch sử liên tục và cùng timestamp của 16 turbine.
- Mẫu cũ quá 20 phút: giữ kết quả cũ, hiện cảnh báo và tiếp tục đồng bộ; không đổi target của dự báo cũ thành giờ hiện tại.

## Duy trì hoạt động

Node thu thập/dự báo ngay cả khi không có trình duyệt. Mỗi model version + origin + turbine chỉ có một bản ghi dự báo; kết quả còn sau khi restart. Worker lỗi sẽ được khởi động lại, sự cố nguồn được báo và thử lại theo chu kỳ.

Chỉ chạy một tiến trình Node thu thập SCADA cho cùng một database để tránh ghi trùng. Mất điện, Windows sleep hoặc dừng WSL vẫn làm dịch vụ ngừng chạy.

Để đóng gói toàn bộ runtime cho EC2, chạy từ `web/`:

```bash
bash deploy/package-ec2.sh /đường/dẫn/ec2-full-deploy.tar.gz
```

Gói chỉ chứa mã web/runtime, hai mô hình XGBoost sản xuất (kèm danh sách đặc trưng, khoảng dự báo ~80%, thông tin huấn luyện lại và chỉ số kiểm định), báo cáo đánh giá `docs/production_holdout.md`, file dependency tối thiểu (numpy, pandas, scikit-learn, xgboost-cpu; không cần PyTorch) và hướng dẫn EC2 tại `README.md` bên trong archive. Không kèm notebook, checkpoint thử nghiệm, dữ liệu huấn luyện, database, secrets, `.venv` hoặc `node_modules`. Hướng dẫn trong archive cài Node.js 22.12+, Python 3.10+ và các thư viện suy luận đã pin; sau đó tạo user ADMIN mới trên EC2. Gói dùng systemd để tự khởi động lại dịch vụ khi process lỗi. EC2 cần truy cập HTTPS ra ngoài tới Google Sheets, logger SCADA và `previous-runs-api.open-meteo.com`.

## Cấu hình môi trường

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `PORT` | `8502` | Cổng Node |
| `HOST` | `0.0.0.0` | Địa chỉ lắng nghe |
| `PYTHON_BIN` | `.venv/bin/python` ở root repo | Python có thư viện ML |
| `SCADA_LOGGER_URL` | `http://54.224.71.217` | Export lịch sử, tải một lần khi khởi động web |
| `SCADA_POLL_MS` | `30000` | Chu kỳ đọc mẫu Realtime từ Google Sheet, tối thiểu 10 giây |
| `FORECAST_DB` | `logs/scada_history.sqlite3` | SQLite, nên đặt đường dẫn tuyệt đối |
| `AUTH_DB` | `logs/auth.sqlite3` | Database riêng cho tài khoản, phiên và API token |
| `SCADA_OFFLINE` | chưa đặt | Đặt `1` để kiểm tra bằng dữ liệu đã lưu |
| `OPEN_METEO_API_KEY` | chưa đặt | Dùng Open-Meteo customer API khi có giấy phép thương mại; để trống thì dùng API công khai cho đánh giá local |
| `RATE_LIMIT_MAX` | `200` | Số request `/api/*` tối đa mỗi địa chỉ IP trong một cửa sổ; vượt thì trả `429` kèm `Retry-After`. `/api/v1/*` (có token) và file giao diện không bị tính |
| `RATE_LIMIT_WINDOW_MS` | `3600000` | Độ dài cửa sổ đếm (mặc định 1 giờ) |
| `REPORT_DIR` | `logs/reports` | Thư mục lưu file báo cáo .docx/.pdf (không bị xóa theo chu kỳ 45 ngày) |
| `REPORT_SCHEDULER` | `1` | Đặt `0` để tắt lịch gửi báo cáo tự động (vẫn xuất tay được) |

### Đầu vào dự báo 1 tuần

Dự báo 1 ngày/1 tuần cần ngày gốc có đủ 144 mẫu cho cả 16 turbine và ít nhất 7 ngày hoàn chỉnh trong 40 ngày gần nhất. Vị trí nhà máy (~8,549627°B, 104,930838°Đ) được tính từ tọa độ WGS84/UTM 48N của 16 turbine trong báo cáo DNV tại `dataset/reference/10457607-VNHO-R-01-A -  Energy production assessment of the Vien An Wind Farm.pdf`, phụ lục E-4. Worker lấy bản tin lưu trữ từ Open-Meteo Previous Runs API (GFS, ECMWF IFS, ICON; khoảng ba yêu cầu mỗi giờ, có cache), đúng nguồn dùng khi huấn luyện: với ngày mục tiêu D+k chỉ dùng bản tin phát hành trước mốc D. Một điểm lưới thời tiết được áp dụng cho toàn bộ 16 turbine. Kết quả 112 giá trị (7 ngày × 16 turbine) được ghi vào SQLite cùng mốc đầu vào và mốc dự báo; trình duyệt chỉ đọc kết quả đã ghi. Tab 1 tuần cho xem 2 tuần (tuần trước và tuần hiện tại) hoặc 3 tuần (thêm tuần kế tiếp), căn theo thứ Hai–Chủ nhật. Nếu ngày dự báo thứ 7 nằm ở tuần kế tiếp thì cần chọn khung 3 tuần để xem điểm đó.

Khi có đủ dữ liệu trước một mốc cũ (tối đa 14 ngày), worker tạo dự báo hồi cứu chỉ từ dữ liệu và bản tin có trước mốc đó. Bản ghi mang `kind=replay`, hiển thị màu xám nét đứt, chỉ dùng bước dự báo ngày kế tiếp để so sánh số đo cùng ngày. Mỗi chu kỳ bổ sung tối đa ba mốc hồi cứu 1 tuần; dữ liệu đã lưu không bị tính lại. Lịch sử 1 tuần có thể xem tối đa 21 ngày; các API cũ giữ giới hạn 7 ngày cho những horizon khác.

Mô hình theo ngày được huấn luyện bằng chính loại bản tin dự báo này, không phải thời tiết thực đo. Gió/hướng gió/nhiệt độ trên Google Sheet là một giá trị chung cho cả nhà máy từ cảm biến khác với anemometer của turbine, nên mô hình không dùng các số đo này làm đầu vào. Độ chính xác trên dữ liệu kiểm định và trên dữ liệu trực tiếp tháng 11/2026 được ghi trong `evaluation/reports/production_holdout.md`. Khoảng ~80% có thể quá hẹp khi nhà máy vận hành khác thường (tháng 11/2026: chỉ 51–69% số ngày nằm trong khoảng). API công khai Open-Meteo dành cho sử dụng phi thương mại theo điều khoản của nhà cung cấp; triển khai thương mại cần cấu hình gói phù hợp.

API: `/api/snapshot`, `/api/events`, `/api/health`, `/api/history`, `/api/export` giữ nguyên hợp đồng cũ. Trang Log dùng `GET /api/log?start=…&end=…&turbine=0&horizon=10m&limit=100&offset=0`; `horizon` nhận `10m`, `1h`, `1d` hoặc `1w`. `turbine=0` là tất cả turbine, `1..16` là turbine cụ thể. Mặc định `view=measurements`: mốc 10m là một mẫu SCADA, mốc 1h là trung bình sáu mẫu SCADA hoàn chỉnh trong giờ Việt Nam (dự báo là trung bình sáu dự báo +60 phút tương ứng), mốc 1d là trung bình 144 mẫu hoàn chỉnh, mốc 1w là trung bình các ngày hoàn chỉnh trong tuần lịch Thứ Hai–Chủ nhật. Tuần đang diễn ra có thể chưa đủ bảy ngày; trường `actual_days` cho biết số ngày thực tế. Dự báo thiếu ở một mốc được để trống. Với `horizon=1d` hoặc `1w`, đặt `view=forecasts` để đọc các bản ghi dự báo đã lưu theo lúc phát hành, kể cả ngày/tuần tương lai chưa có số đo; dự báo 1w được nhóm theo tuần lịch và `forecast_days` cho biết số ngày dự báo trong từng tuần. `GET /api/log.csv` tải CSV theo cùng bộ lọc. Khoảng lọc tối đa 7 ngày, riêng 1w là 21 ngày.

API đọc dành cho hệ thống khác: `GET /api/v1/log` có cùng tham số và JSON như `/api/log`, yêu cầu `Authorization: Bearer <token>`. Endpoint tiếp tục chấp nhận `LOG_API_TOKEN` dùng chung và bổ sung token cá nhân đã được ADMIN duyệt với scope `log:read`. Không đặt token trong React, URL hay mã nguồn. Phản hồi JSON gồm `rows`, `total`, `limit`, `offset`; các timestamp dùng offset `+07:00`. Trang Log đọc phân trang tối đa 100 hàng/lượt; API chấp nhận tối đa 500 hàng/lượt. CSV yêu cầu cả `start` và `end`, rồi stream theo trang để giữ mức dùng bộ nhớ ổn định.

`GET /api/v1/data` là endpoint gộp dành cho hệ thống khác. Endpoint bắt buộc Bearer token đang hoạt động (`LOG_API_TOKEN` hoặc token cá nhân đã được ADMIN duyệt với scope `log:read`); thiếu/sai/thu hồi token sẽ nhận `401 Unauthorized`. Mỗi lần gọi trả snapshot realtime mới nhất của web cùng toàn bộ log SCADA và dự báo LSTM 10m trong 24 giờ gần nhất (giữ nguyên hợp đồng hiện có), tối đa 20.000 dòng. Dữ liệu lịch sử gồm công suất, nhiệt độ, tốc độ/hướng gió, công suất dự báo, thời điểm gốc/đích dự báo, model version, thời điểm tạo và loại dự báo. Thời gian trong `range` dùng UTC ISO 8601; timestamp từng bản ghi giữ múi giờ `+07:00`.

```bash
curl -H "Authorization: Bearer $LOG_API_TOKEN" \
  "http://localhost:8502/api/v1/data"
```

Response có dạng `{generated_at, range: {from, to}, realtime: {snapshot, service_error}, history: {rows, total, horizon, limit, offset}}`. Đây là API pull: mỗi request lấy snapshot realtime tại thời điểm gọi; client có thể gọi lại theo chu kỳ cần dùng.

Ví dụ gọi API từ máy chạy Node (giữ token trong secret manager hoặc biến môi trường của ứng dụng gọi):

```bash
curl -H "Authorization: Bearer $LOG_API_TOKEN" \
  "http://localhost:8502/api/v1/log?start=2026-11-01T00:00:00%2B07:00&end=2026-11-02T00:00:00%2B07:00&turbine=0&limit=100&offset=0"
```

## Đăng nhập và quản lý tài khoản

- Dashboard và Log công khai, không cần đăng nhập. Trang sử dụng các endpoint đọc nội bộ `/api/snapshot`, `/api/events`, `/api/history`, `/api/log` và `/api/export` để hiển thị dữ liệu. API tích hợp cho ứng dụng/hệ thống khác ở `/api/v1/log` và `/api/v1/data` vẫn yêu cầu Bearer token; người dùng đăng nhập để gửi yêu cầu cấp token, ADMIN duyệt trước khi sử dụng. `/api/health` tiếp tục công khai để health check.
- Không có đăng ký công khai. Tạo ADMIN đầu tiên trong terminal WSL:

```bash
cd ~/projects/capacity_forecasting/web
node backend/admin.mjs create-admin
```

  Lệnh hỏi username, Gmail và mật khẩu (tối thiểu 6 ký tự, chỉ gồm chữ, số và `@`, nhập ẩn). ADMIN đăng nhập rồi vào tab **Quản trị** để tạo USER, xem trạng thái online/offline, khóa/mở khóa hoặc vô hiệu hóa tài khoản. USER mới dùng mật khẩu mặc định `123456` và bắt buộc đổi ngay lần đăng nhập đầu tiên.
- USER có thể xin đặt lại mật khẩu bằng username và Gmail đã gắn với tài khoản. ADMIN duyệt yêu cầu; hệ thống gửi link dùng một lần, hết hạn sau 30 phút, để USER tự đặt mật khẩu.
- USER gửi yêu cầu API token `log:read`; ADMIN duyệt. USER tự nhận token một lần trong trang **Tài khoản**. Database chỉ lưu hash; ADMIN xem được chủ sở hữu, scope, tên, trạng thái, thời gian dùng gần nhất và có quyền thu hồi, không xem được chuỗi bí mật.
- Có thể reset mật khẩu USER tại máy chủ nếu cần:

```bash
cd ~/projects/capacity_forecasting/web
node backend/admin.mjs reset-password operator01
```

### Cấu hình email và database xác thực

- Database tài khoản, phiên, yêu cầu reset và API token được lưu riêng tại `logs/auth.sqlite3`; SCADA tiếp tục ở `logs/scada_history.sqlite3`. `AUTH_DB` có thể trỏ tới một file auth riêng khác. Sao lưu hai file độc lập.
- Email gửi bằng Gmail SMTP. Tạo Google App Password và cấu hình `SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=465`, `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM`, cùng `APP_BASE_URL` (URL người dùng mở web). Không dùng mật khẩu Gmail thường và không commit secrets.
- Với systemd, đặt secrets trong `/etc/wind-dashboard/auth.env` với quyền đọc hạn chế cho user service, rồi restart dịch vụ. Có mẫu tên biến tại `.env.example`; Node không tự đọc file `.env`.
- Khi dùng HTTPS, đặt `APP_BASE_URL` thành `https://...`; session cookie sẽ có cờ `Secure`. Không dùng reset email trên deployment trước khi cấu hình SMTP và URL chính xác.
- Bearer token người dùng gửi tới `/api/v1/log` giống token dùng chung: `Authorization: Bearer <token>`. Khi thu hồi token, quyền truy cập bị ngắt ngay.

### Báo cáo tự động (Quản trị › Report)

- Mỗi ngày vào giờ gửi (mặc định 01:00 giờ Việt Nam) máy chủ lập báo cáo ngày của hôm trước; thứ Hai gửi kèm báo cáo tuần (dự báo thứ Hai – Chủ nhật, đối chiếu tuần trước). Một email, đính kèm .docx và .pdf.
- Số liệu lấy từ SCADA và dự báo đã lưu (`webapp/service/report.py`); thông tin đơn vị, người ký, người nhận, mẫu email và đội hỗ trợ do ADMIN nhập ở tab Report, lưu trong `report_settings` của `FORECAST_DB`.
- Gửi email cần `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS` (không cần `APP_BASE_URL`). Gửi lỗi thì tự gửi lại sau 15 phút, tối đa 3 lần; ADMIN có thể bấm Gửi lại.
- “Tải về” lập bản xem trước không cấp số; “Gửi email ngay” cấp số chính thức (đánh riêng cho báo cáo ngày và tuần, từ 001 mỗi năm). Ngày chưa kết thúc thì số liệu chốt đến lúc bấm.
- Khởi động lần đầu sau giờ gửi thì bắt đầu gửi từ hôm sau. Chưa có chữ ký số: ô ký ghi “Văn bản được lập tự động từ hệ thống”.

## Kiểm tra

```bash
# Từ web/
npm test
npm run build
# Từ root repo
.venv/bin/python -m unittest discover -s tests -p 'test_react_service.py'
```

Kiểm tra API chạy server tạm, dùng SQLite riêng trong thư mục tạm. Các kiểm tra không train hoặc ghi đè checkpoint/dataset.
