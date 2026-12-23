# Hướng dẫn chạy và triển khai EC2 · Wind Farm Forecast Dashboard

Tài liệu này dành cho người tiếp nhận hệ thống. Đọc theo thứ tự: chọn bản, chạy thử trên máy, đóng gói, triển khai EC2, vận hành, nâng cấp và khôi phục.

Mô tả chi tiết mô hình nằm ở `README.md`. Mô tả API và tài khoản nằm ở `web/README.md`.

## 1. Hai bản của hệ thống

| Bản | Nhánh Git | Gói phát hành | Nội dung |
|---|---|---|---|
| **Đang chạy (production)** | `main` | `release/production/` | Dự báo XGBoost cho 10 phút, 1 giờ, 1 ngày và 1 tuần; khoảng ~80%; báo cáo tự động; tài khoản và API token. |
| **Thử nghiệm NSMO** | `experiment/nsmo-trial` | `release/nsmo-trial/` | Toàn bộ bản đang chạy, cộng thêm bản tin dự báo theo mẫu NSMO chạy song song. Đường thử nghiệm là nét chấm hồng trên biểu đồ. Admin xem kết quả ở tab **Quản trị → Developer log**. Thử nghiệm đóng ngày 19/12/2026. |

Bản thử nghiệm không thay thế dự báo đang triển khai. Mọi lỗi của phần thử nghiệm được tách riêng và không làm hỏng dự báo chính.

## 2. Yêu cầu

- Linux x86_64: Ubuntu 22.04 trở lên, hoặc WSL2 trên Windows.
- **Node.js ≥ 22.12** và **Python ≥ 3.10**. EC2 hiện tại chạy Ubuntu 26.04, Node 22.22 và Python 3.14.
- Kết nối HTTPS ra ngoài tới:
  - Google Sheets (SCADA realtime);
  - `previous-runs-api.open-meteo.com` (bản tin thời tiết GFS, ECMWF IFS, ICON);
  - Gmail SMTP, nếu dùng email.
- Không cần GPU, PyTorch, hay dữ liệu huấn luyện để chạy dịch vụ.

### File mô hình không có trên GitHub

`.gitignore` loại trừ trọng số mô hình `models/xgboost_*/model.json` và dữ liệu `dataset/`. Vì vậy một bản clone từ GitHub **chưa chạy dự báo được** và chưa đóng gói được.

Có hai cách lấy mô hình:

1. **Dùng gói phát hành** trong `release/`. Đây là cách khuyến nghị. Gói đã có đủ mô hình sản xuất, giao diện đã build và các script cài đặt.
2. **Chép từ máy gốc**. Chép hai thư mục `models/xgboost_short_horizon/` và `models/xgboost_daily_nwp/` từ máy gốc vào repo. Mỗi thư mục cần đủ: `model.json`, `feature_names.json`, `metrics.json`, `selection_metrics.json`, `band_model.json`, `band.json`.

Muốn huấn luyện lại thì cần dữ liệu gốc. Xem `README.md`. Không tự huấn luyện lại khi chưa có kế hoạch kiểm định được duyệt.

## 3. Chạy trên máy (local)

Chạy từ thư mục gốc của repo, trong Linux hoặc WSL. Không trộn Node của Windows với Python của Linux.

```bash
# Python: môi trường chạy dịch vụ
python3 -m venv .venv
.venv/bin/python -m pip install -r web/deploy/requirements-ec2.txt
# Dùng requirements.txt thay cho dòng trên nếu cần cả công cụ huấn luyện/đánh giá.

# Node + giao diện
cd web
npm ci
npm run build
PORT=8502 npm run start
```

Sau đó mở http://localhost:8502. Node tự chạy Python từ `../.venv/bin/python`. Có thể đổi bằng biến `PYTHON_BIN`.

Tạo tài khoản ADMIN đầu tiên. Lệnh này hỏi username, Gmail và mật khẩu:

```bash
cd web
node backend/admin.mjs create-admin
```

Mặc định dữ liệu được lưu ở `logs/scada_history.sqlite3`, và tài khoản ở `logs/auth.sqlite3`.

Không chạy hai tiến trình Node cùng thu thập SCADA vào một database.

Để chạy kiểm tra trên dữ liệu đã lưu mà không đọc SCADA mới, đặt `SCADA_OFFLINE=1`.

Để chạy thử song song với một bản khác trên cùng máy, dùng cổng riêng và database riêng:

```bash
PORT=8599 FORECAST_DB=/tmp/test.sqlite3 AUTH_DB=/tmp/auth.sqlite3 npm run start
```

### Kiểm tra trước khi triển khai

```bash
# Từ thư mục gốc
.venv/bin/python -m unittest discover -s tests
# Từ web/
npm test
npm run build
```

Các kiểm tra không train mô hình và không ghi vào database thật.

## 4. Đóng gói cho EC2

Bỏ qua bước này nếu đã có gói trong `release/`.

Lấy đúng nhánh, đảm bảo đã có file mô hình (mục 2), rồi chạy:

```bash
git checkout main                    # hoặc experiment/nsmo-trial
bash web/deploy/package-ec2.sh /đường/dẫn/wind-dashboard.tar.gz
```

Script này làm các việc sau:
- build giao diện React;
- chép mã chạy, mô hình sản xuất, script cài đặt và tài liệu.

Gói **không** chứa:
- database;
- mật khẩu hoặc secrets;
- `.venv` hoặc `node_modules`;
- dữ liệu huấn luyện.

Bản thử nghiệm đóng gói thêm `webapp/service/nsmo_trial.py` và `models/nsmo_trial/`.

## 5. Triển khai lần đầu lên EC2

### 5.1 Chuẩn bị máy

Instance đang dùng là `m7i-flex.large` (2 vCPU, 8 GiB RAM). Cần trống ít nhất 10 GB đĩa.

Cài Node và Python:

```bash
sudo apt update
sudo apt install -y ca-certificates curl python3 python3-venv python3-pip build-essential
curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
sudo apt install -y nodejs
node --version && python3 --version
```

Cấu hình Security Group:
- **SSH (22):** chỉ mở cho IP quản trị.
- **Cổng web:** mở cổng 80, hoặc 8502 (xem mục 5.4).

Dashboard và các API đọc dữ liệu là công khai. Nếu cần giới hạn người xem, hãy chặn bằng Security Group hoặc đặt sau reverse proxy có HTTPS.

### 5.2 Tải gói lên và giải nén

```bash
# Trên máy có gói
scp -i KEY.pem release/production/wind-dashboard-production-*.tar.gz ubuntu@EC2_IP:/tmp/wind-dashboard.tar.gz

# Trên EC2
sudo tar -xzf /tmp/wind-dashboard.tar.gz -C /opt      # tạo /opt/wind-dashboard
cd /opt/wind-dashboard
sudo bash web/deploy/setup-ec2.sh
```

`setup-ec2.sh` thực hiện các bước sau:
- tạo user hệ thống `winddash` và thư mục dữ liệu `/var/lib/wind-dashboard`;
- tạo `.venv` và cài thư viện đã pin: numpy, pandas, xgboost-cpu, scikit-learn, python-docx, reportlab;
- chạy `npm ci --omit=dev`;
- nạp thử từng mô hình;
- cài service systemd `wind-dashboard` và khởi động.

### 5.3 Cấu hình `/etc/wind-dashboard.env`

Lần cài đầu, setup tạo file này từ `web/deploy/wind-dashboard.env.example`. Mở file để sửa:

```bash
sudo nano /etc/wind-dashboard.env
sudo chmod 640 /etc/wind-dashboard.env && sudo chown root:winddash /etc/wind-dashboard.env
```

| Biến | Bắt buộc | Ý nghĩa |
|---|---|---|
| `PORT` | có | Cổng web. EC2 hiện tại dùng `80`. |
| `HOST` | có | `0.0.0.0` |
| `PYTHON_BIN` | có | `/opt/wind-dashboard/.venv/bin/python` |
| `FORECAST_DB` | có | `/var/lib/wind-dashboard/scada_history.sqlite3` |
| `AUTH_DB` | có | `/var/lib/wind-dashboard/auth.sqlite3` |
| `APP_BASE_URL` | có | URL người dùng mở, ví dụ `http://EC2_IP`. Dùng cho link đặt lại mật khẩu. |
| `SCADA_POLL_MS` | không | Chu kỳ đọc Google Sheet. Mặc định 30000. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM` | không | Gmail SMTP (cần App Password). Cần để gửi email đặt lại mật khẩu hoặc báo cáo. |
| `REPORT_EMAIL` | không | **Gửi email báo cáo đang khóa.** Chỉ đặt `REPORT_EMAIL=1` khi đã thống nhất danh sách người nhận. |
| `REPORT_DIR` | không | Thư mục lưu báo cáo .docx/.pdf, ví dụ `/var/lib/wind-dashboard/reports`. |
| `REPORT_SCHEDULER` | không | Đặt `0` để tắt lịch tạo báo cáo tự động. |
| `RATE_LIMIT_MAX`, `RATE_LIMIT_WINDOW_MS` | không | Giới hạn số request `/api/*` mỗi IP. Mặc định 200 request mỗi giờ. ADMIN đã đăng nhập và token `/api/v1/*` không bị giới hạn. |
| `OPEN_METEO_API_KEY` | không | Khóa Open-Meteo trả phí, dùng khi khai thác thương mại. |
| `LOG_API_TOKEN` | không | Token dùng chung cũ cho `/api/v1/*`. |

Không đưa file này vào Git hoặc vào gói phát hành.

Sửa xong thì khởi động lại: `sudo systemctl restart wind-dashboard`.

### 5.4 Chạy ở cổng 80

Service chạy bằng user không có quyền root. Muốn dùng `PORT=80` thì phải cấp quyền mở cổng thấp. EC2 hiện tại đang làm đúng như sau:

```bash
sudo mkdir -p /etc/systemd/system/wind-dashboard.service.d
sudo tee /etc/systemd/system/wind-dashboard.service.d/port80.conf >/dev/null <<'EOF'
[Service]
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
EOF
sudo systemctl daemon-reload && sudo systemctl restart wind-dashboard
```

Nếu không làm bước này thì dùng `PORT=8502` và mở cổng 8502 trên Security Group.

### 5.5 Tạo ADMIN đầu tiên

```bash
sudo -u winddash env \
  PYTHON_BIN=/opt/wind-dashboard/.venv/bin/python \
  FORECAST_DB=/var/lib/wind-dashboard/scada_history.sqlite3 \
  AUTH_DB=/var/lib/wind-dashboard/auth.sqlite3 \
  /usr/bin/node /opt/wind-dashboard/web/backend/admin.mjs create-admin
```

### 5.6 Kiểm tra

```bash
curl -fsS http://127.0.0.1:80/api/health        # thay 80 bằng PORT đang dùng
sudo systemctl status wind-dashboard --no-pager
sudo journalctl -u wind-dashboard -n 100 --no-pager
```

`/api/health` trả `ready: true` khi đã có kết quả dự báo.

Hệ thống không tải lịch sử từ cloud. Lịch sử SCADA chỉ được tự tổng hợp từ các lần đọc Google Sheet. Mỗi tab dự báo chỉ mở khi đủ số mốc; trước đó tab hiện "cần …, hiện có …":
- **10m và 1h:** cần 144 mẫu 10 phút liên tục của cả 16 turbine (khoảng 24 giờ sau lần chạy đầu).
- **1d và 1w:** cần một ngày gốc đủ dữ liệu và ít nhất 7 ngày hoàn chỉnh trong 40 ngày gần nhất (khoảng 8 ngày sau lần chạy đầu).

Hệ thống không tự lấp các mốc SCADA bị thiếu: một mốc bị lỡ làm việc đếm 144 mẫu bắt đầu lại. Khi nâng cấp, giữ nguyên `FORECAST_DB` để không phải tích lũy lại từ đầu.

## 6. Vận hành

```bash
sudo systemctl restart|stop|start wind-dashboard
sudo journalctl -u wind-dashboard -f
```

### Sao lưu

Dữ liệu nằm ngoài thư mục ứng dụng, ở `/var/lib/wind-dashboard/` (`scada_history.sqlite3` và `auth.sqlite3`). Vì vậy thay bản ứng dụng không làm mất dữ liệu.

Sao lưu bằng API backup của SQLite. Cách này an toàn kể cả khi service đang chạy:

```bash
sudo -u winddash /opt/wind-dashboard/.venv/bin/python - <<'EOF'
import sqlite3
for name in ('scada_history', 'auth'):
    src = sqlite3.connect(f'/var/lib/wind-dashboard/{name}.sqlite3')
    dst = sqlite3.connect(f'/var/lib/wind-dashboard/{name}-backup.sqlite3')
    src.backup(dst); dst.close(); src.close()
EOF
```

Lịch sử SCADA và dự báo được giữ 45 ngày. Báo cáo trong `REPORT_DIR` không bị xóa theo chu kỳ này.

## 7. Nâng cấp hoặc chuyển giữa hai bản

Ví dụ dưới đây chuyển từ bản thử nghiệm về bản đang chạy, hoặc nâng lên gói mới:

```bash
sudo systemctl stop wind-dashboard
STAMP=$(date +%Y%m%d-%H%M%S)
sudo mv /opt/wind-dashboard /opt/wind-dashboard.$STAMP             # giữ bản cũ để khôi phục
sudo tar -xzf /tmp/wind-dashboard.tar.gz -C /opt
cd /opt/wind-dashboard && sudo bash web/deploy/setup-ec2.sh        # cài lại .venv, node_modules, service
sudo systemctl restart wind-dashboard
```

- Không xóa `/var/lib/wind-dashboard` và `/etc/wind-dashboard.env`.
- File `port80.conf` nằm ở `/etc/systemd/system/`, nên vẫn giữ nguyên sau khi nâng cấp.
- Bản thử nghiệm ghi bản tin vào các bảng riêng trong `FORECAST_DB`. Khi quay về bản đang chạy, các bảng đó vẫn còn nhưng không được dùng và không gây lỗi.

### Khôi phục (rollback)

```bash
sudo systemctl stop wind-dashboard
sudo mv /opt/wind-dashboard /opt/wind-dashboard.failed
sudo mv /opt/wind-dashboard.<STAMP> /opt/wind-dashboard
sudo systemctl start wind-dashboard
```

## 8. Lưu ý về bản thử nghiệm NSMO

Phần này áp dụng cho nhánh `experiment/nsmo-trial`.

- **Căn cứ:** QĐ 1022/QĐ-NSMO, Hướng dẫn 01/HD-NLTT và Công văn 1499/NSMO-NLTT. Văn bản gốc không có trong repo.
- **Bản tin:**
  - Ngày tới (D+1, D+2; chu kỳ 15 phút): phát hành 08:00, hạn 08:30.
  - Tuần tới (chu kỳ 30 phút): phát hành 06:30 thứ Ba, hạn 07:00.
  - Chu kỳ tới: 18 chu kỳ 15 phút, chậm nhất 5 phút trước mỗi chu kỳ.
- **Chấm điểm:** APE = |Pdb − Ptt| / Pđm × 100, gộp thành MAPE theo ngày.
  - Bản tin trễ hoặc thiếu tính 100%.
  - Ngưỡng 2025: tuần ≤ 18%, ngày ≤ 18%, chu kỳ ≤ 14,5%.
- **Chưa xác nhận:** Pđm đang tạm lấy 49,6 MW (16 × 3,1 MW). Chưa loại trừ các chu kỳ bị cắt giảm công suất, vì chưa có dữ liệu điều độ.
- **Cấu hình phương pháp:**
  - Tham số đã hiệu chỉnh nằm ở `models/nsmo_trial/curves.json`.
  - Hiệu chỉnh lại bằng `python -m training.fit_nsmo_trial`.
  - Kiểm tra độc lập bằng `python -m evaluation.backtest_nsmo_trial`.
- **Sau 19/12/2026:** hệ thống ngừng phát hành bản tin mới. Developer log vẫn hiển thị kết quả để đánh giá.
- **Đổi ngày đóng:** đặt biến môi trường `TRIAL_END=YYYY-MM-DD` trong `/etc/wind-dashboard.env` (mặc định 2026-12-19).
