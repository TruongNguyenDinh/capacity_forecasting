# Tài liệu mô hình Temporal Fusion Transformer (TFT) — Dự báo công suất trạm gió

## 1. Mục tiêu bài toán

Dự báo tổng công suất phát của trạm điện gió (`PlantPower`, tổng công suất tức thời của 7 turbine, đơn vị kW) tại thời điểm **10 phút tiếp theo**, dựa trên dữ liệu SCADA đo được của 2 giờ trước đó (12 bước × 10 phút).

- **Input:** 35 đặc trưng SCADA đo được theo thời gian thực (wind speed, temperature, công suất từng turbine, hướng gió đã biến đổi sin/cos) của 7 turbine.
- **Output:** 1 giá trị `PlantPower` dự báo cho bước thời gian kế tiếp.
- **Tần suất dữ liệu:** 10 phút/mẫu.

## 2. Vì sao chọn TFT

Temporal Fusion Transformer (Lim et al., 2021) là kiến trúc deep learning chuyên cho bài toán dự báo chuỗi thời gian đa biến, đa bước (multi-horizon). So với các kiến trúc RNN/LSTM thuần, TFT có 3 điểm mạnh phù hợp với bài toán:

1. **Variable Selection Network (VSN):** tự động học trọng số quan trọng của từng biến đầu vào tại mỗi bước thời gian — hữu ích vì trạm gió có 35 đặc trưng tương quan cao (wind speed giữa các turbine tương quan 0.94–0.99), TFT giúp giảm nhiễu từ các biến dư thừa mà không cần chọn đặc trưng thủ công.
2. **Gated Residual Network (GRN):** cho phép mô hình học quan hệ phi tuyến giữa wind speed và power (đường cong công suất có 4 vùng: cut-in, tăng tuyến tính, bão hòa ở rated power, giảm khi gió quá mạnh) mà không cần đặc trưng hoá thủ công dạng phi tuyến.
3. **Multi-head Attention:** giúp mô hình "nhìn lại" các thời điểm quan trọng trong quá khứ thay vì chỉ dựa vào trạng thái ẩn cuối cùng như LSTM thuần, đồng thời cho khả năng diễn giải (attention weights) — biết mô hình đang chú ý vào giai đoạn nào trong 2 giờ lịch sử.
4. Hỗ trợ output dạng **quantile** (dự báo theo khoảng, không chỉ 1 điểm), quan trọng với dữ liệu có tính stochastic cao như tốc độ gió.

## 3. Pipeline chuẩn bị dữ liệu

Thực hiện trong `train_tft.ipynb`, theo thứ tự:

| Bước | Nội dung |
|---|---|
| Load dữ liệu | Đọc `data_cleaned.csv`, parse `PCTimeStamp` sang datetime, loại bỏ các dòng timestamp không hợp lệ, sắp xếp theo thời gian |
| Nhận diện cột | Tự động tìm 4 nhóm cột theo pattern tên: `Ambient WindSpeed`, `Ambient WindDir`, `Ambient Temp.`, `Grid Production Power` — mỗi nhóm gồm 7 cột (1/turbine) |
| Làm sạch công suất | Clip các giá trị công suất âm (tiêu thụ phụ trợ khi turbine không phát điện) về 0 |
| Biến đổi hướng gió | Chuyển `WindDir` (độ, 0–360°) sang `sin`/`cos` — cần thiết vì hướng gió là biến dạng vòng tròn (350° và 10° về bản chất gần nhau nhưng khác xa nhau về giá trị số nếu không biến đổi) |
| Tính target | `PlantPower` = tổng công suất 7 turbine (yêu cầu đủ cả 7 giá trị hợp lệ, dùng `min_count=7`) |
| Chọn đặc trưng | 35 đặc trưng: 7 wind speed + 7 temperature + 7 power (từng turbine) + 14 (7×2 sin/cos hướng gió) |
| Chuẩn hoá tên cột | Loại bỏ ký tự đặc biệt (`.`, `(`, `)`, khoảng trắng, `-`) trong tên cột vì `pytorch_forecasting` không chấp nhận các ký tự này |
| Loại bỏ dòng thiếu dữ liệu | Drop các dòng có `NaN` ở đặc trưng hoặc target |
| Kiểm tra tính liên tục 10 phút | Loại các dòng mà khoảng cách với dòng trước không đúng 10 phút |
| Tạo `time_idx` | Chỉ số nguyên tăng dần theo thứ tự dòng (`np.arange`), dùng làm trục thời gian cho `TimeSeriesDataSet` |
| Gán `group_id` | Gán hằng số `"wind_farm"` cho mọi dòng — vì bài toán coi cả trạm là 1 chuỗi thời gian duy nhất (không tách theo từng turbine) |
| Chia tập | Theo thời gian (không xáo trộn): 70% train / 15% validation / 15% test |

## 4. Khai báo kiểu biến cho TFT (`TimeSeriesDataSet`)

TFT phân loại input thành các nhóm khác nhau tuỳ theo tính khả dụng tại thời điểm dự báo:

| Nhóm | Biến | Ý nghĩa |
|---|---|---|
| `time_varying_known_reals` | `time_idx` | Biết trước tại mọi thời điểm (kể cả tương lai) |
| `time_varying_unknown_reals` | 35 đặc trưng SCADA + `PlantPower` | Chỉ biết trong quá khứ, không biết trước cho tương lai |
| `target` | `PlantPower` | Biến cần dự báo |
| `group_ids` | `group_id` | Định danh chuỗi thời gian (ở đây chỉ có 1 nhóm) |

**Cấu hình cửa sổ thời gian:**
- `min_encoder_length = max_encoder_length = LOOKBACK = 12` (2 giờ lịch sử)
- `min_prediction_length = max_prediction_length = HORIZON = 1` (dự báo 1 bước, 10 phút tới)
- `target_normalizer = GroupNormalizer(transformation="softplus")` — chuẩn hoá theo nhóm, dùng biến đổi `softplus` để đảm bảo giá trị dự báo không âm (công suất luôn ≥ 0)
- `add_relative_time_idx=True`, `add_target_scales=True`, `add_encoder_length=True` — các đặc trưng phụ trợ TFT tự sinh thêm, giúp mô hình biết vị trí tương đối trong cửa sổ và scale của chuỗi

## 5. Kiến trúc & hyperparameter của mô hình (`model.py`)

Hàm `build_tft()` đóng gói việc khởi tạo `TemporalFusionTransformer` từ `pytorch_forecasting`, với các tham số:

| Tham số | Giá trị mặc định | Vai trò |
|---|---|---|
| `hidden_size` | 64 | Kích thước không gian ẩn của các GRN/LSTM trong mô hình — quyết định "sức chứa" (capacity) tổng thể |
| `attention_head_size` | 4 | Số đầu của multi-head attention |
| `hidden_continuous_size` | 32 | Kích thước embedding cho mỗi biến liên tục trước khi vào Variable Selection Network |
| `lstm_layers` | 1 | Số lớp LSTM trong encoder/decoder |
| `dropout` | 0.2 | Tỉ lệ dropout, chống overfitting |
| `learning_rate` | 1e-3 | Tốc độ học ban đầu |
| `weight_decay` | 1e-4 | L2 regularization |
| `optimizer` | `"adam"` | Thuật toán tối ưu |
| `loss` | `"mae"` hoặc `"quantile"` | Xem mục 6 |
| `reduce_on_plateau_patience` | 10 | Số epoch chờ trước khi giảm learning rate nếu validation loss không cải thiện |

**Số lượng tham số huấn luyện:** được in ra qua hàm phụ trợ `count_parameters()`, tính tổng `numel()` của mọi tham số có `requires_grad=True`.

## 6. Hàm mất mát (Loss)

`build_tft()` hỗ trợ 2 chế độ:

- **`loss="mae"`** (mặc định): dự báo điểm (point forecast), `output_size=1`. Model chỉ trả về 1 giá trị công suất dự đoán duy nhất cho mỗi bước.
- **`loss="quantile"`**: dự báo theo khoảng tin cậy (probabilistic forecast) dùng `QuantileLoss` mặc định với 7 mức quantile (0.02, 0.1, 0.25, 0.5, 0.75, 0.9, 0.98). `output_size` được set tự động bằng số lượng quantile. Khi dùng chế độ này, output của model có thêm 1 chiều (quantile) — code xử lý dự đoán ở downstream cần chọn quantile trung vị (0.5, thường là index giữa) nếu muốn lấy 1 giá trị điểm để so sánh với thực tế.

Trong `train_tft.ipynb`, model được khởi tạo với `loss="quantile"`.

## 7. Quy trình huấn luyện

Sử dụng `pytorch_lightning` (`lightning.pytorch`) để quản lý vòng lặp huấn luyện:

- **Callbacks:**
  - `ModelCheckpoint`: lưu checkpoint có `val_loss` thấp nhất (`save_top_k=1`), theo dõi mỗi epoch.
  - `EarlyStopping`: dừng huấn luyện nếu `val_loss` không cải thiện tối thiểu `min_delta=1e-4` sau `patience=30` epoch liên tiếp.
  - `LearningRateMonitor`: ghi log learning rate theo từng epoch (phối hợp với `ReduceLROnPlateau` được cấu hình sẵn trong `build_tft`).
  - `EpochLogger` (tự định nghĩa): in ra `train_loss`/`val_loss` sau mỗi epoch dưới dạng dễ đọc.
- **Trainer:** `max_epochs=50`, chạy trên GPU nếu khả dụng (`torch.cuda.is_available()`), `gradient_clip_val=1.0` để tránh exploding gradient, `precision=32`.
- **Tối ưu:** Adam + `ReduceLROnPlateau` (tự động giảm learning rate khi validation loss chững lại).

## 8. Đánh giá mô hình

Sau khi huấn luyện, load lại checkpoint tốt nhất (`best_model_path`) và chạy trên tập test, tính 4 chỉ số:

| Chỉ số | Công thức | Ý nghĩa |
|---|---|---|
| **MAE** | `mean(\|actual - predicted\|)` | Sai số tuyệt đối trung bình, đơn vị kW |
| **RMSE** | `sqrt(mean((actual - predicted)²))` | Nhạy với sai số lớn/ngoại lệ hơn MAE |
| **MAEP** | `MAE / RATED_POWER × 100%` | MAE chuẩn hoá theo công suất định mức toàn trạm (7 × 4200.192 kW) — không phụ thuộc vào actual tức thời, phản ánh đúng độ chính xác tổng thể |
| **MAPE** | `mean(\|actual - predicted\| / actual) × 100%` | Sai số tương đối trung bình (chỉ tính trên các mẫu `actual ≠ 0`) |

## 9. Hạn chế đã biết & hướng cải thiện

- **`time_idx` giả định liên tục tuyệt đối:** bước "CHECK 10-MINUTE CONTINUITY" chỉ loại bỏ dòng đầu tiên ngay sau một khoảng hở dữ liệu, nhưng `time_idx = np.arange(len(df))` sau đó coi mọi dòng còn lại là liên tiếp về mặt chỉ số — nếu dữ liệu có nhiều khoảng hở nhỏ rải rác (dữ liệu gốc có ~1% giá trị thiếu), một số cửa sổ lookback có thể vô tình ghép các đoạn thời gian cách xa nhau lại như thể liên tục. Khắc phục: tính `time_idx` từ thời gian thực và dùng `allow_missing_timesteps=True`.
- **`HORIZON=1` chưa khai thác hết sức mạnh multi-horizon của TFT:** kiến trúc TFT vốn thiết kế để dự báo nhiều bước cùng lúc; với horizon=1, phần decoder đa bước gần như không có tác dụng.
- **MAPE có thể gây hiểu lầm với dữ liệu công suất gió:** vì có nhiều thời điểm actual gần 0 (gần ngưỡng cut-in gió), MAPE dễ bị "nổ" dù sai số tuyệt đối nhỏ — nên đọc kèm MAEP để có bức tranh chính xác hơn.
- **Không có known-future reals ngoài `time_idx`:** các đặc trưng lịch (giờ trong ngày, mùa) chưa được đưa vào `time_varying_known_reals`, trong khi đây là nhánh input mà TFT tận dụng tốt nếu có.
- **Horizon dài hơn (ngày/tuần) đòi hỏi thay đổi thiết kế:** để dự báo xa hơn 10 phút, cần hoặc (a) chuyển sang direct multi-horizon (`max_prediction_length` lớn hơn, ví dụ 144 bước cho 1 ngày), hoặc (b) bổ sung dữ liệu dự báo thời tiết thực (NWP) làm known-future input — vì các đặc trưng SCADA hiện tại chỉ được đo thực tế trong quá khứ, không có sẵn cho tương lai.