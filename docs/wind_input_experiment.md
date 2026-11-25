# Thử nghiệm thêm gió dự báo vào mô hình công suất

## Mục tiêu

So sánh mô hình XGBoost dự báo công suất hiện tại với mô hình nhận thêm tốc độ gió do một mô hình riêng dự báo. Thử nghiệm riêng cho các khoảng 1 ngày và 1 tuần.

## Cách thử

- Dữ liệu nguồn: `dataset/final/wind_turbine_10min.csv.gz` và dữ liệu ngày có đủ 144 mẫu trong `dataset/final/wind_turbine_daily.csv.gz` ở checkout chính.
- Chia dữ liệu theo thời gian; mốc bắt đầu đánh giá là `2025-11-07`.
- Mô hình gió dùng tốc độ/hướng gió, nhiệt độ đã đo đến ngày phát dự báo, các giá trị gió những ngày trước, lịch và mã tuabin. Không đưa số đo thời tiết tương lai vào đầu vào.
- Các dự báo gió để huấn luyện mô hình công suất được tạo theo từng đoạn thời gian mà mô hình gió chưa được học đoạn đó. Nhờ vậy mô hình công suất không được nhìn thấy gió tương lai thực đo khi học.
- Hai mô hình công suất được huấn luyện và chấm trên cùng các dòng dữ liệu.
- Đây là kết quả đánh giá theo thời gian trong dự án, chưa phải tập kiểm tra độc lập cuối cùng.

## Kết quả

| Khoảng dự báo | Sai số tuyệt đối trung bình của gió dự báo | Sai số gió nếu giữ nguyên giá trị ngày đầu | Công suất không có gió tương lai (MAE / RMSE) | Công suất có gió dự báo (MAE / RMSE) | Thay đổi MAE công suất |
|---|---:|---:|---:|---:|---:|
| 1 ngày | 1.108 m/s | 1.107 m/s | 387.45 / 505.12 kW | 385.24 / 501.06 kW | giảm 0.57% |
| 1 tuần, gộp 7 ngày | 1.596 m/s | 1.859 m/s | 596.54 / 739.51 kW | 601.07 / 747.36 kW | tăng 0.76% |

Với 1 ngày, mô hình gió chưa dự báo tốt hơn cách giữ nguyên số đo hiện tại; mức giảm sai số công suất rất nhỏ. Với 1 tuần, mô hình gió dự báo tốt hơn cách giữ nguyên tốc độ gió, nhưng thông tin đó chưa giúp dự báo công suất tốt hơn. Sai số công suất tăng ở phần lớn các ngày trong tuần, nhất là ngày 3–6.

## Kết luận tạm thời

Chưa nên đưa mô hình dự báo gió nối tầng vào quy trình chính. Có thể giữ làm thử nghiệm và kiểm tra lại với nhiều mốc thời gian hoặc dữ liệu dự báo thời tiết lịch sử thực sự được phát hành trước thời điểm cần dự báo. Dự án hiện lưu số đo gió, không lưu các bản tin dự báo gió trong quá khứ; vì vậy thử nghiệm này đo khả năng dự báo gió từ số đo trước đó, không tái hiện được dự báo thời tiết khi vận hành.

## Tệp

- Mã thử nghiệm: `training/experiment_wind_input.py`
- Kết quả chi tiết, theo từng ngày dự báo: `evaluation/experiments/wind_input/1d/metrics.json` và `evaluation/experiments/wind_input/1w/metrics.json`
- Bảng dự báo để tự phân tích: các tệp `validation_predictions.csv.gz` cùng thư mục với từng báo cáo chỉ số.
- Mô hình gió và mô hình công suất trong thử nghiệm: `wind_model.json` và `power_model_with_wind.json` trong cùng các thư mục kết quả.
