# Tài liệu dữ liệu và mô hình dự báo

Tài liệu này mô tả luồng xử lý và các mô hình theo mã nguồn, checkpoint và cấu hình hiện có trong repository. Phân biệt rõ **mô hình đã huấn luyện/đánh giá** với **mô hình đang được backend gọi khi chạy web**.

## 1. Dataset được xử lý như thế nào?

### 1.1 Nguồn dữ liệu

Hai nguồn lịch sử được hợp nhất:

- `dataset/raw/all/`: các file CSV SCADA, thường có chu kỳ lấy mẫu 10 phút.
- `dataset/raw/vacm/`: các file Excel `WT*.xls` lưu dữ liệu lịch sử.

`preprocessing/new_dataset_sources.py` đổi tên cột của mỗi nguồn sang schema dùng chung, ép kiểu timestamp, turbine và các giá trị đo. Bảng chuẩn gồm:

| Cột | Ý nghĩa | Đơn vị |
| --- | --- | --- |
| `timestamp` | Thời điểm đo | thời gian trong file nguồn |
| `turbine` | Mã turbine, từ 1 đến 16 | — |
| `active_power_kw` | Công suất tác dụng | kW |
| `wind_speed_m_s` | Tốc độ gió | m/s |
| `wind_direction_deg` | Hướng gió tính từ Bắc | độ |
| `temperature_c` | Nhiệt độ không khí | °C |

Timestamp được parse nhưng bước nhập dữ liệu lịch sử **không tự đổi múi giờ**. Các nguồn ghép với nhau phải dùng cùng quy ước giờ. Dữ liệu SCADA live của web được chuẩn hóa về giờ Việt Nam; cần giữ điểm này nhất quán khi đưa thêm nguồn khác.

### 1.2 Gộp, khử trùng lặp và gắn cờ chất lượng

Lệnh dựng dataset chuẩn:

```bash
python -m preprocessing.prepare_new_dataset
```

Quy trình trong `preprocessing/prepare_new_dataset.py` và `preprocessing/new_dataset_transform.py`:

1. Đọc CSV và Excel, chuẩn hóa tên cột và kiểu số.
2. Từ chối timestamp/turbine bị thiếu, turbine không nguyên hoặc nằm ngoài 1–16.
3. Nếu một khóa `(timestamp, turbine)` xuất hiện nhiều lần và các giá trị đo giống nhau, giữ một hàng và lưu dấu vết các file nguồn trong `source_files`.
4. Nếu các hàng trùng khóa có giá trị đo xung đột, dừng xử lý để tránh tự chọn một phép đo sai.
5. Sắp xếp theo timestamp và turbine, sau đó thêm các cờ chất lượng. Bản ghi nguồn không bị âm thầm sửa.

Các cờ chất lượng:

| Cờ | Điều kiện |
| --- | --- |
| `flag_wind_speed_negative` | tốc độ gió < 0 |
| `flag_wind_direction_out_of_range` | hướng gió ngoài `[0, 360)` |
| `flag_temperature_suspect` | nhiệt độ < 0 hoặc > 60 °C |
| `flag_power_out_of_range` | công suất < 0 hoặc > 3.100 kW |

Ngưỡng 3.100 kW là **quy tắc gắn cờ dữ liệu của pipeline chuẩn**, không chứng minh rằng công suất thực tế không thể cao hơn. Dataset chuẩn vẫn giữ giá trị đo và cờ để có thể rà soát. Một số pipeline huấn luyện thông thường sẽ mask công suất bị gắn cờ thành thiếu; thí nghiệm LSTM 10 phút `nonnegative_keep_high_power` có chính sách khác: đưa công suất âm về 0 và giữ nguyên giá trị cao hơn 3.100 kW.

### 1.3 Dataset chuẩn 10 phút

Đầu ra mặc định là:

```text
dataset/final/wind_turbine_10min.csv.gz
```

Đây là dữ liệu dạng dài (*long format*): mỗi hàng là **một turbine tại một timestamp**, không phải một hàng chứa 16 turbine. Vì vậy, một mốc thời gian đủ 16 turbine tạo 16 hàng. Dataset có thể có các mốc thiếu hoặc turbine bắt đầu ghi ở thời điểm khác nhau; không nên mặc định rằng mọi ngày đều đủ dữ liệu.

Trong bước chuẩn bị đầu vào model (`preprocessing/forecasting_data.py`):

- Kiểm tra các cột bắt buộc và khóa timestamp/turbine trùng.
- Tạo biểu diễn hướng gió dạng `wind_direction_sin` và `wind_direction_cos`. Cách này tránh coi 359° và 1° là hai hướng cách xa nhau.
- Tạo đặc trưng chu kỳ cho giờ, thứ trong tuần và ngày trong năm bằng sin/cos.
- Căn dữ liệu theo chu kỳ 10 phút cho từng turbine. Không nội suy công suất qua khoảng trống dài.
- Chỉ forward-fill tối đa hai bước cho một số đặc trưng đầu vào; các cửa sổ có khoảng ngắt không hợp lệ sẽ bị loại.
- Chia train/validation theo thời gian, không xáo trộn ngẫu nhiên các timestamp.

Pipeline model mặc định mask các phép đo không hợp lệ thay vì sửa file chuẩn. Bộ chuẩn hóa của LSTM được fit trên phần train trước cutoff, không fit trên validation.

### 1.4 Dataset trung bình ngày

Tạo dataset ngày bằng lệnh:

```bash
python -m preprocessing.prepare_daily_dataset
```

Đầu ra:

```text
dataset/final/wind_turbine_daily.csv.gz
```

Mỗi turbine có tối đa một hàng mỗi ngày. Công suất trong ngày là trung bình các phép đo hợp lệ của **turbine đó trong ngày đó**. Với chu kỳ 10 phút, một ngày có `6 × 24 = 144` mẫu. Mặc định script chỉ giữ turbine-ngày có đủ 144 mẫu hợp lệ cho từng đại lượng được tổng hợp; có thể thay ngưỡng bằng `--minimum-samples`.

Do đó, số hàng giảm mạnh là đúng: 144 hàng 10 phút của cùng một turbine trong một ngày được gom thành một hàng ngày. Dữ liệu không bị mất do chia cho 144 trên toàn bộ nhà máy, và không gộp 16 turbine thành một turbine. Ngày thiếu mẫu bị loại khỏi dataset ngày mặc định, không được tự điền thành ngày hoàn chỉnh.

Ví dụ, một ngày đủ dữ liệu của 16 turbine có `16 × 144 = 2.304` hàng 10 phút, sau khi tổng hợp còn tối đa 16 hàng ngày (một hàng/turbine). Nếu chia tổng số hàng 10 phút cho 144 thì đó là ước lượng số **turbine-ngày** trước khi loại các ngày thiếu mẫu, không phải số ngày lịch của toàn nhà máy.

Hướng gió ngày được tính trung bình trên sin/cos rồi đổi lại sang độ; không lấy trung bình số học trực tiếp của góc. File ngày có thêm `sample_count` và `coverage` để kiểm tra độ phủ. TFT daily-complete chỉ nhận hàng `sample_count=144`.

### 1.5 Dựng và kiểm tra lại dữ liệu

```bash
python -m preprocessing.prepare_new_dataset
python -m preprocessing.prepare_daily_dataset
```

Hai lệnh trên ghi lại các file đầu ra tương ứng. Trước khi huấn luyện nên kiểm tra khoảng ngày, số turbine, số hàng mỗi turbine, timestamp trùng, cờ chất lượng và tỷ lệ đủ mẫu của dataset ngày.

## 2. Các mô hình 10 phút, 1 giờ và 1 tuần dự đoán gì?

### 2.1 Phân biệt khoảng đầu vào và khoảng dự báo

Độ dài dữ liệu quá khứ đưa vào model (*lookback/encoder*) khác với độ xa của dự báo (*horizon*). Ví dụ, model có thể đọc lịch sử một ngày rồi chỉ dự đoán mẫu 10 phút kế tiếp. Để dự đoán một tuần, model hiện tại học trên dữ liệu ngày và xuất ra 7 giá trị ngày; không phải chạy đệ quy 1.008 lần dự báo 10 phút.

Các mô hình được huấn luyện theo chuỗi từng turbine và dùng chung trọng số giữa nhiều turbine. Khi cần công suất toàn nhà máy, cộng dự báo turbine tại cùng mốc thời gian; chỉ nên cộng khi đủ 16 turbine hoặc phải hiển thị rõ số turbine có dữ liệu.

### 2.2 Dự báo 10 phút — LSTM

**Mục tiêu:** công suất tác dụng của turbine tại mẫu 10 phút kế tiếp.

- **Tần suất dữ liệu:** 10 phút.
- **Đầu vào huấn luyện:** chuỗi 144 bước gần nhất cho mỗi cửa sổ (khoảng 24 giờ mẫu), với công suất, nhiệt độ, tốc độ gió, hướng gió sin/cos và đặc trưng lịch sin/cos. LSTM dùng một bộ trọng số chung; mô hình này không có biến turbine-ID riêng trong danh sách đặc trưng LSTM.
- **Đầu ra mỗi turbine:** một số công suất tại `origin + 10 phút`.
- **Kiến trúc:** LSTM hai lớp, attention gộp thông tin các bước trong cửa sổ, rồi lớp hồi quy tạo giá trị công suất.
- **Huấn luyện:** MAE loss; checkpoint tốt nhất được chọn theo MAE trên validation theo thời gian.

Backend local hiện dùng checkpoint `models/lstm_10m/`. Trước khi dự báo, backend đợi lịch sử SCADA liên tục và đủ cho cả 16 turbine; ngưỡng cấu hình đang là 145 timestamp liên tiếp. Mô hình lấy 144 bước gần nhất làm encoder. Mỗi khi có mốc SCADA mới, nó dự báo mốc +10 phút. Vì vậy, **không cần chờ một ngày mới chạy dự báo**; cần có đủ lịch sử đầu vào để tạo cửa sổ ban đầu.

Ngoài LSTM chính, backend đang chạy song song thí nghiệm `models/lstm_10m_nonnegative_keep_high_power/`. Nhánh thử nghiệm chỉ đưa công suất âm về 0 và không chặn công suất cao ở 3.100 kW; đường dự báo này được phân biệt với model chính trên biểu đồ. Đây là hai checkpoint riêng.

### 2.3 Dự báo 1 giờ — TFT

**Mục tiêu:** quỹ đạo công suất gồm sáu mẫu 10 phút liên tiếp trong giờ tới, không chỉ một giá trị tại cuối giờ.

- **Tần suất dữ liệu/target:** 10 phút.
- **Đầu vào TFT hiện tại:** 144 bước encoder, tương đương khoảng một ngày dữ liệu lịch sử; huấn luyện theo các chuỗi turbine và có đặc trưng ngữ cảnh trung bình nhà máy.
- **Đầu ra mỗi turbine:** 6 giá trị tại `+10`, `+20`, `+30`, `+40`, `+50` và `+60` phút.
- **Đặc trưng biết trước:** thời gian trong ngày, thứ trong tuần và ngày trong năm dưới dạng chu kỳ sin/cos.
- **Đặc trưng đo được:** công suất, thời tiết quan trắc và ngữ cảnh nhà máy được dùng từ encoder/quá khứ. Bản TFT 1 giờ hiện lưu ở `models/tft_1h/` không được huấn luyện với thời tiết dự báo tương lai.

TFT học chung trên các turbine nhưng giữ mã turbine làm biến nhóm tĩnh; so với LSTM 10 phút đang chạy, nó không phải cùng đầu ra hoặc cùng chu kỳ dữ liệu.

### 2.4 Dự báo 1 tuần — TFT trên dữ liệu ngày

**Mục tiêu:** trung bình công suất theo ngày cho từng ngày trong 7 ngày kế tiếp, không phải 1.008 mẫu 10 phút và cũng không phải tổng điện năng tuần.

- **Dữ liệu:** `wind_turbine_daily.csv.gz`, mỗi mẫu là công suất trung bình ngày của một turbine; chỉ giữ ngày đủ 144 mẫu 10 phút.
- **Đầu vào TFT:** 7 bước ngày quá khứ (encoder length 7) trong checkpoint thí nghiệm hiện tại.
- **Đầu ra mỗi turbine:** 7 giá trị daily-mean, từ ngày kế tiếp đến ngày thứ bảy.
- **Đặc trưng:** lịch tương lai đã biết và ngữ cảnh turbine/nhà máy. Checkpoint đang có là `models/tft_1w_future_weather/`.

**Giới hạn quan trọng về thời tiết:** checkpoint `tft_1w_future_weather` được huấn luyện với thời tiết **đã quan trắc của chính ngày mục tiêu** (`future_observed_weather=true`). Khi đánh giá lịch sử, model được nhìn thấy thời tiết thực tế ngày cần dự đoán. Đây là thí nghiệm kiểu *oracle*, không phải điều kiện dự báo thật. Khi dự báo một tuần trong tương lai, thời tiết thực tế chưa tồn tại; cần cung cấp dự báo thời tiết 7 ngày với đúng các biến/đơn vị/chu kỳ đã huấn luyện, hoặc huấn luyện lại model không dùng thời tiết tương lai. Kết quả của checkpoint oracle không nên được hiểu như độ chính xác sẽ đạt khi triển khai trực tiếp.

### 2.5 Quy trình train và ý nghĩa metric

Các script train mặc định sắp xếp theo thời gian, lấy 80% timestamp đầu cho train và 20% cuối cho validation. Có thể đặt cutoff cụ thể bằng `--training-cutoff`. Validation được dùng để theo dõi chất lượng và dừng sớm/chọn checkpoint; đây **không phải một test set độc lập**.

Ví dụ:

```bash
python -m training.train_lstm 10m
python -m training.train_tft 1h
python -m training.train_tft 1w --future-observed-weather
```

Kết quả model và metadata thường được lưu dưới `models/<model>_<horizon>/`: checkpoint, scaler (đối với LSTM), cutoff, cấu hình đặc trưng và metric. Nếu train lại cùng thư mục, checkpoint cũ có thể bị ghi đè; dùng `--output-dir` riêng để giữ các phiên bản so sánh.

MAE là sai lệch tuyệt đối trung bình theo kW; RMSE phạt mạnh hơn những sai lệch lớn. MAPE có thể mất ổn định khi công suất thực tế gần 0. Với mô hình 1 giờ/1 tuần, cần xem metric theo từng lead (từng bước dự báo), từng turbine và giai đoạn thời gian; MAE gộp có thể che khuất các thời điểm bắt đỉnh/đáy kém.

### 2.6 Trạng thái chạy hiện tại

- **Backend local:** đang suy luận LSTM 10 phút chính và LSTM 10 phút thử nghiệm song song. Lịch sử và dự báo được ghi vào SQLite trên đĩa.
- **Checkpoint TFT 1 giờ và TFT 1 tuần:** đã có mã train/đánh giá và artifact trong `models/`, nhưng worker live hiện tại chưa gọi hai checkpoint này để phát dự báo trực tiếp.
- **EC2:** chỉ nhận, lưu và hiển thị dữ liệu được đẩy từ local; EC2 không chạy Python, không tải checkpoint và không tự suy luận model.

Vì vậy, một model có checkpoint hoặc có tab trên giao diện chưa đồng nghĩa nó đã được nối vào luồng dự báo live. Muốn bật TFT 1 giờ/1 tuần cần hoàn tất bộ tạo đầu vào live đúng schema/tần suất, đặc biệt là nguồn dự báo thời tiết cho bản 1 tuần, rồi mới nối worker và ghi rõ phiên bản model.

## Tham chiếu mã nguồn

- Dựng dataset chuẩn: `preprocessing/new_dataset_sources.py`, `preprocessing/new_dataset_transform.py`, `preprocessing/prepare_new_dataset.py`.
- Tạo dataset ngày: `preprocessing/prepare_daily_dataset.py`.
- Chuẩn hóa/đặc trưng và horizon: `preprocessing/forecasting_data.py`.
- Cửa sổ LSTM: `preprocessing/lstm_data.py`; kiến trúc: `models/lstm/model.py`.
- Dataset TFT: `preprocessing/tft_data.py`; kiến trúc: `models/tft/model.py`.
- Training: `training/train_lstm.py`, `training/train_tft.py`, `training/train_xgboost.py`.
- Live inference hiện tại: `webapp/live_forecast.py`, `webapp/service/worker.py`.

