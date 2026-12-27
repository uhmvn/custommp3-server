# CustomMP3 server

Chương trình chạy trên server trong nhà (ZimaOS, CasaOS hoặc Linux có Docker) để máy nghe nhạc CustomMP3 mở được YouTube, SoundCloud và TV. Server tìm bài, đổi sang định dạng máy phát được, truyền sang máy và có trang web theo dõi máy.

## Cài bằng một lệnh

1. Trên máy CustomMP3 (firmware 1.5.0 trở lên), mở **Cài đặt, Server nhạc**. Máy hiện mã 10 số.
2. Trên ZimaOS, bật SSH hoặc Web-based terminal trong Settings, General, Developer mode. Mở dòng lệnh rồi chạy:

```sh
curl -fsSL https://raw.githubusercontent.com/uhmvn/custommp3-server/main/install.sh | sudo sh
```

3. Nhập mã 10 số khi được hỏi. Lệnh chỉ hỏi mã một lần, trước khi tải chương trình.

Máy và server dùng chung mạng trong nhà sẽ tự tìm thấy nhau. Trang theo dõi nằm ở `http://địa-chỉ-server:8765`, đăng nhập bằng mã đó.

## Các lệnh khác

Thêm phần này vào sau chữ `sh` của lệnh cài:

| Muốn làm | Thêm |
| --- | --- |
| Cập nhật chương trình (giữ mã cũ) | không cần thêm, chạy lại lệnh cài |
| Nhập mã khác | `-s -- code` |
| Xem trạng thái và nhật ký | `-s -- status` |
| Gỡ hết | `-s -- remove` |

Nếu cổng 8765 đã có chương trình khác dùng, thay `sudo sh` bằng `sudo CM_PORT=8790 sh`.

## Dữ liệu và bảo mật

- Mọi thứ nằm trong `/DATA/AppData/custommp3-server` (máy Linux khác: `/opt/custommp3-server`). Danh sách kênh TV ở `data/channels.json`.
- Mã 10 số là khóa chung của máy và server. Ai không có mã thì không dùng được server và không xem được trang theo dõi. Nhập sai 10 lần trong 10 phút thì phải chờ.
- Server dùng HTTP thường, chỉ dành cho mạng trong nhà. Đừng mở cổng 8765 ra Internet.
- YouTube hay thay đổi, nên yt-dlp được tải bản mới mỗi lần server khởi động, và server tự khởi động lại mỗi ngày một lần lúc máy không phát.
- Chỉ mở được nội dung công khai. Hãy tôn trọng bản quyền và điều khoản của YouTube, SoundCloud.

## Dành cho người viết chương trình

Thử không cần Internet: `pip install yt-dlp imageio-ffmpeg`, rồi `python test/test_server.py`. Cách máy và server tìm nhau nằm trong `app/link.py`.
