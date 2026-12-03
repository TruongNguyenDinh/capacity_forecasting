# Thiết kế đăng nhập và quản lý tài khoản

## Mục tiêu

- Yêu cầu đăng nhập trước khi xem Dashboard và Log trên web.
- Không có chức năng đăng ký công khai.
- Chỉ ADMIN được tạo, khóa, mở khóa và quản lý tài khoản USER.
- ADMIN có trang quản trị riêng để quản lý tài khoản và yêu cầu API token.
- Giữ nguyên các API hiện có, đặc biệt hợp đồng của `/api/v1/log`.

## Lưu trữ

- Dùng SQLite riêng tại `logs/auth.sqlite3` cho tài khoản, phiên đăng nhập, hiện diện online và API token.
- Giữ nguyên `logs/scada_history.sqlite3` cho dữ liệu SCADA, dự báo và lịch sử. Không thêm bảng xác thực vào database này.
- Đường dẫn database xác thực cấu hình qua `AUTH_DB`, mặc định là đường dẫn tuyệt đối tới `logs/auth.sqlite3` trong repository. Khi chạy EC2, đặt file trên volume lưu trữ bền vững và sao lưu riêng.
- Không lưu mật khẩu hoặc token API dạng rõ. Mật khẩu dùng `scrypt` với salt riêng; chuỗi token tạo ngẫu nhiên, chỉ hiển thị một lần lúc cấp và trong database chỉ lưu hash.

## Luồng đăng nhập và phân quyền

- Tạo ADMIN đầu tiên bằng lệnh CLI có tương tác trong terminal; không có mật khẩu mặc định hay trang bootstrap công khai.
- ADMIN đăng nhập tại trang đăng nhập chung rồi vào trang riêng `/admin/users`.
- ADMIN tạo USER bằng username và mật khẩu tạm; USER phải đổi mật khẩu ở lần đăng nhập đầu tiên.
- Không có nút hoặc endpoint đăng ký công khai.
- Khi tạo USER, ADMIN gắn một địa chỉ email đã xác nhận với tài khoản. USER có thể gửi yêu cầu đặt lại mật khẩu bằng username và email này; email không khớp thì không tạo yêu cầu hợp lệ.
- ADMIN xem và duyệt/từ chối yêu cầu đặt lại mật khẩu. Khi duyệt, hệ thống gửi email đến địa chỉ đã gắn với tài khoản, chứa link đặt mật khẩu mới dùng một lần, hết hạn sau 30 phút. USER tự đặt mật khẩu trên link; mật khẩu không được gửi qua email. Link đã dùng/hết hạn không dùng lại được, và các session cũ bị thu hồi sau khi đổi mật khẩu.
- Gửi email qua Gmail SMTP cấu hình bằng secrets trong môi trường (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`) và URL công khai (`APP_BASE_URL`). Không ghi SMTP secret hoặc reset token vào log.
- Session dùng cookie `HttpOnly`, `SameSite=Lax`, `Secure` khi chạy HTTPS; session hết hạn sau 12 giờ và bị thu hồi khi đăng xuất, đổi mật khẩu, khóa hoặc xóa tài khoản. Endpoint thay đổi dữ liệu kiểm tra CSRF/origin.
- Người chưa đăng nhập chỉ truy cập được endpoint đăng nhập/reset và tài nguyên cần thiết để tải giao diện. Các API Dashboard/Log dùng bởi trình duyệt yêu cầu session hợp lệ. `/api/health` tiếp tục công khai và giữ response hiện tại để health check/consumer cũ không bị ảnh hưởng.
- API ngoài `/api/v1/log` tiếp tục dùng Bearer token `LOG_API_TOKEN` hiện tại, không bị chuyển sang session cookie. Hợp đồng API và dữ liệu trả về được giữ nguyên.

## Trang ADMIN

- Danh sách tài khoản hiển thị username, vai trò, trạng thái tài khoản và trạng thái hiện diện.
- Trang chi tiết tài khoản hiển thị online/offline, hoạt động gần nhất, khóa/mở khóa, xóa và quyền API.
- Online được xác định theo heartbeat/hoạt động xác thực trong vòng 2 phút; khi offline, hiển thị thời điểm hoạt động cuối cùng. Đăng xuất ghi nhận thời điểm logout.
- Xóa tài khoản là xóa mềm: vô hiệu hóa đăng nhập, thu hồi session/token, giữ lại bản ghi kiểm toán. Không xóa lịch sử SCADA.
- ADMIN không thể khóa hoặc xóa chính tài khoản ADMIN cuối cùng đang hoạt động.

## Yêu cầu API token

- USER có thể gửi yêu cầu token với tên và quyền đọc được yêu cầu; hiện tại quyền chỉ là đọc log (`log:read`). Không cấp quyền ghi dữ liệu qua token này.
- ADMIN thấy người yêu cầu, tên/quyền, thời điểm yêu cầu, trạng thái, thời điểm cấp và lần sử dụng gần nhất; ADMIN có thể duyệt, từ chối hoặc thu hồi.
- Khi duyệt yêu cầu, USER được phép bấm “Nhận token”; server tạo token ngẫu nhiên, trả chuỗi rõ đúng một lần trong response cho USER đó và chỉ lưu hash. ADMIN quản lý metadata và thu hồi token nhưng không xem được chuỗi bí mật.
- `/api/v1/log` tiếp tục chấp nhận Bearer `LOG_API_TOKEN` hiện tại và bổ sung Bearer token người dùng đang hoạt động với scope `log:read`. Token cá nhân không có quyền ghi; thu hồi token có hiệu lực ngay. Giữ nguyên đường dẫn, tham số và response contract để client hiện tại không bị ảnh hưởng.

## Bảo mật và vận hành

- Thêm rate limit cho đăng nhập và thông báo lỗi chung để không tiết lộ username nào tồn tại.
- Ghi audit event cho đăng nhập thất bại/thành công, tạo/khóa/mở khóa/xóa tài khoản, duyệt/từ chối/thu hồi token; không ghi mật khẩu, cookie hay token rõ vào log.
- Thêm lệnh quản trị an toàn để tạo ADMIN đầu tiên và đặt lại mật khẩu tài khoản khi cần.
- Không thay đổi chức năng đồng bộ SCADA, dự báo nền, lưu lịch sử hoặc đẩy dữ liệu lên EC2.

## Kiểm tra chấp nhận

- Người chưa đăng nhập được chuyển tới trang đăng nhập; đăng nhập đúng quyền USER chỉ xem Dashboard/Log, không vào trang ADMIN.
- ADMIN tạo USER, khóa/mở khóa, thu hồi session và xóa mềm được; USER không thể tự tạo tài khoản.
- Presence chuyển online/offline đúng theo hoạt động và thời điểm cuối được hiển thị.
- Luồng yêu cầu, duyệt, xem một lần và thu hồi token hoạt động; chỉ hash token được lưu.
- Endpoint `/api/v1/log` tiếp tục đáp ứng bằng Bearer token cũ; các API/luồng hiện có không đổi response contract.
- Dữ liệu xác thực chỉ ghi vào `logs/auth.sqlite3`; database SCADA giữ nguyên schema và dữ liệu.

## Cần duyệt

Đây là đề xuất triển khai theo lựa chọn Node session + SQLite đã thống nhất. Các mặc định đã chốt: database xác thực tách riêng, xóa mềm, online trong 2 phút, token chỉ xem một lần và chỉ cấp quyền đọc log, khôi phục mật khẩu qua yêu cầu ADMIN duyệt rồi gửi link đặt lại dùng một lần qua email.
