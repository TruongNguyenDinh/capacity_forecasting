# Thử nghiệm dự báo công suất với dữ liệu thời tiết cập nhật

## Câu hỏi

Khi SCADA cập nhật sau mỗi 10 phút, liệu dự báo thời tiết đã được phát hành trước thời điểm đó có giúp dự báo công suất một giờ tiếp theo tốt hơn không? Thử nghiệm này mô phỏng một dự báo mới ở mỗi mốc 10 phút; mỗi dự báo gồm sáu mốc đích từ +10 đến +60 phút. Các mốc đích không bị dịch theo giờ đồng hồ: ví dụ dự báo phát lúc 12:30 sẽ có các mốc 12:40, 12:50, …, 13:30.

## Dữ liệu và cách đánh giá

- SCADA thời gian thực lấy từ `http://54.224.71.217/`, có 2.409 mốc 10 phút và 16 tuabin trong khoảng 2026-11-04 20:40 đến 2026-11-21 14:00 (giờ Việt Nam).
- Dữ liệu trước đó của dự án dùng để huấn luyện từ 2026-10-01 đến trước mốc SCADA mới. 20% cuối của phần này dùng để chọn số vòng huấn luyện; sau đó mô hình được huấn luyện lại trên toàn bộ giai đoạn trước SCADA mới.
- Dự báo thời tiết lịch sử lấy từ Open-Meteo Single Runs API, mô hình GFS Global. Chỉ dùng chu kỳ đã có trước giờ phát dự báo ít nhất 6 tiếng; thông tin dự báo theo giờ được nội suy tới mốc 10 phút. Một số chu kỳ thiếu gió được thay bằng chu kỳ hoàn chỉnh gần nhất trước đó.
- So sánh trên cùng 215.118 dòng kiểm tra hợp lệ (16 tuabin, nhiều mốc dự báo, từ 10 đến 60 phút). Sai số là MAE/RMSE công suất theo kW.
- Các biến thể: số đo hiện tại; thêm tốc độ gió dự báo; thêm đầy đủ nhiệt độ, tốc độ/hướng gió và gió giật dự báo; thêm cả độ chênh hướng/tốc độ gió/nhiệt độ dự báo so với số đo lúc phát dự báo. Biến thể dùng thời tiết thực đo trong tương lai chỉ là mức tham khảo lý tưởng, không dùng được khi vận hành.

## Kết quả

| Đầu vào mô hình | MAE (kW) | RMSE (kW) | MAE so với mô hình cơ sở |
|---|---:|---:|---:|
| Số đo hiện tại | 949.47 | 1,196.61 | — |
| Thêm tốc độ gió dự báo | 887.72 | 1,110.46 | giảm 6.5% |
| Thêm toàn bộ dự báo thời tiết | 671.54 | 841.80 | giảm 29.3% |
| Thêm dự báo thời tiết và độ thay đổi so với hiện tại | **625.90** | **764.12** | **giảm 34.1%** |
| Thời tiết thực tế ở thời điểm tương lai (chỉ để tham khảo) | 397.93 | 513.01 | giảm 58.1% |

Trong 10.895 trường hợp dự báo mà gió thực đo tăng ít nhất 1,5 m/s từ lúc phát dự báo đến lúc cần dự báo, MAE là 1.346 kW với mô hình cơ sở, 989 kW khi thêm toàn bộ dự báo thời tiết và **932 kW** khi thêm độ thay đổi thời tiết. Ở mốc +10 phút, các con số tương ứng là 1.267, 943 và **888 kW**. Các trường hợp có thời gian dự báo chồng lấp và không phải quan sát độc lập. Kết quả cho thấy cập nhật theo SCADA mỗi 10 phút và đưa dự báo thời tiết vào mô hình giúp giảm sai số sau khi gió bắt đầu tăng; nó không đảm bảo đoán trước mọi đợt gió bất ngờ.

## Diễn giải và giới hạn

- Dự báo không bị nhảy về một lưới giờ mới. Mỗi lần có SCADA mới, hệ thống có thể giữ nguyên lưới 10 phút, tạo lại các mốc dự báo tiếp theo từ thời điểm đó, rồi thay thế phần dự báo cũ còn ở tương lai. Phần thời gian đã qua vẫn giữ kết quả thực đo.
- Mô hình thời tiết GFS có lưới khoảng 25 km, lớn hơn nhiều so với khu vực nhà máy. Tốc độ gió dự báo riêng cũng kém chính xác hơn giữ nguyên tốc độ gió thực đo ở đầu mốc (+1,64 so với +0,71 m/s MAE); lợi ích của biến thể nhiều thời tiết có thể đến từ tổ hợp các biến và cách mô hình kết hợp chúng, không thể kết luận là GFS dự báo gió chính xác tại tuabin.
- SCADA logger lưu một giá trị gió trung bình nhà máy rồi lặp lại trên 16 tuabin. Vì vậy 215.118 dòng không phải 215.118 quan sát độc lập về thời tiết.
- Kỳ kiểm tra mới chỉ khoảng 17 ngày và kỳ huấn luyện trước đó khoảng 35 ngày. Cần bổ sung nhiều tháng và đối chiếu với bản tin dự báo thực sự được lưu tại thời điểm phát hành trước khi cân nhắc triển khai.
- Dữ liệu Open-Meteo Single Runs dùng chu kỳ GFS cụ thể theo thời điểm phát hành; tài liệu API nêu dữ liệu chạy đơn được lưu trữ từ tháng 4/2026 và có độ trễ xuất bản vài giờ. Thử nghiệm áp dụng độ trễ bảo thủ 6 giờ: [Single Runs API](https://open-meteo.com/en/docs/single-runs-api).

## Tệp kết quả

- Mã: `training/experiment_live_weather_input.py`
- Chỉ số: `evaluation/experiments/live_weather_input_subhourly/metrics.json`
- Dự báo trên tập kiểm tra: `evaluation/experiments/live_weather_input_subhourly/validation_predictions.csv.gz`
- Các mô hình: các tệp `.json` trong cùng thư mục kết quả.

Đây là thử nghiệm trong worktree riêng `experiment/wind-forecast-input`; chưa thay đổi hoặc triển khai website chính.
