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

## Dùng ngoài nhà

Ghép máy với server ở nhà một lần trước. Sau đó mở trang theo dõi, mục **Dùng ngoài nhà**, chọn một cách. Máy tự nhận địa chỉ ở lần kết nối kế tiếp. Khi có Wi-Fi, máy tìm server trong nhà trước, không thấy thì gọi địa chỉ ngoài.

| Cách | Cần làm | Lưu ý |
| --- | --- | --- |
| Tailscale Funnel | Cài và đăng nhập Tailscale trên server, chạy `sudo tailscale funnel --bg 8765`, chép địa chỉ `https://...ts.net` vào ô Địa chỉ riêng | Có mã hóa, không cần đụng tới router. Máy không cần cài Tailscale. Tailscale có giới hạn tốc độ |
| Port forwarding | Trên router, chuyển một cổng TCP tới server, cổng 8765. Chọn Mở cổng trên router và nhập cổng ngoài | Không dùng được khi nhà mạng cấp IP dùng chung (CGNAT): IP WAN trên router khác IP trên trang theo dõi. IP nhà đổi lúc máy đang ở ngoài thì phải về nhà nối lại, nên dùng tên miền DDNS với cách Địa chỉ riêng |
| Tên miền, DDNS, proxy của bạn | Nhập `https://ten-mien` hoặc `http://ten-mien:cong` | Proxy phải gửi header `X-Forwarded-For` |

Trang theo dõi không mở ra Internet. Muốn xem từ xa, cài Tailscale trên điện thoại rồi mở địa chỉ Tailscale của server.

## Bảng feed

Máy có mục **Dành cho bạn** cho SoundCloud và YouTube (firmware 1.6.0 trở lên).

- Không cần tài khoản: feed lấy từ những bài đã nghe, nhạc đã thích của tên SoundCloud nhập trong Hub, và nhạc đang thịnh hành.
- **Đăng nhập YouTube** (firmware 1.7.0 trở lên): mở trang theo dõi, mục Đăng nhập YouTube, tạo mã ứng dụng Google miễn phí một lần theo hướng dẫn ở đó. Sau đó bấm Đăng nhập ngay trên máy hoặc trên trang, rồi nhập mã ở google.com/device. Có Kênh đăng ký, Đã thích, Playlist của tôi, và feed trộn từ kênh đăng ký với nhạc giống bài đã thích. Google không cho ứng dụng ngoài lấy đúng trang chủ YouTube.
- Muốn đúng trang chủ YouTube hoặc feed SoundCloud: đăng nhập trên trình duyệt máy tính, xuất tệp `cookies.txt` (định dạng Netscape, bằng tiện ích trình duyệt mà bạn tin tưởng), rồi chọn tệp đó trong trang theo dõi, mục **Tài khoản bằng cookies.txt**.

Tệp này có quyền như đăng nhập, đừng gửi cho ai. Server chỉ giữ phần của YouTube và SoundCloud, và chỉ dùng để lấy feed cùng danh sách của bạn, không dùng khi phát. YouTube có thể khóa tài khoản dùng kiểu này, nên dùng tài khoản phụ. Xuất trong cửa sổ ẩn danh rồi đóng cửa sổ đó thì tệp dùng được lâu hơn.

## Karaoke YouTube

Mở trang của server, mục Karaoke YouTube, dán link video karaoke hoặc playlist (tối đa 200 bài). Server tìm lời có giờ trên lrclib.net theo tên và độ dài của bài. Bài không tìm được thì bấm Thêm lời: nhập "tên bài - ca sĩ" để tìm lại, hoặc dán lời dạng `.lrc`. Trên máy, mở YouTube, Karaoke (firmware 2.1.0 trở lên). Danh sách nằm trong tệp `data/karaoke.json`.

## Tải nhạc và lời bài hát

Mở `http://<địa chỉ server>:8765` trên máy tính hoặc điện thoại ở nhà, đăng nhập bằng mã 10 số, rồi dán link Spotify hoặc SoundCloud vào mục Tải nhạc MP3 về máy này. Mỗi dòng một link: bài hát, playlist, album hoặc trang nghệ sĩ.

Tải từng bài thì nhận một tệp MP3 192 kbit/s có tên, ca sĩ và ảnh bìa. Tải nhiều bài thì nhận tệp ZIP, mỗi playlist một thư mục, kèm lời bài hát (.lrc). Trên 1 GB thì chia thành nhiều phần. Giải nén rồi chép vào thư mục `music` của thẻ nhớ.

Máy (firmware 2.0.0 trở lên) cũng mở được các link này để nghe thẳng, không lưu vào thẻ.

- Âm thanh của Spotify được khóa nên server không lấy từ đó. Server chỉ đọc tên bài công khai rồi tìm bài cùng tên và cùng độ dài trên YouTube. Vài bài có thể ra bản khác.
- Playlist Spotify phải để công khai và lấy được 100 bài đầu.
- Lời chạy theo nhạc lấy từ lrclib.net. Server gửi tên bài và ca sĩ tới đó, không gửi gì khác.
- Chỉ tải nhạc bạn có quyền dùng.

## Trình duyệt

Máy có app **Trình duyệt** (firmware 1.8.0 trở lên). Trang web chạy trong một Chrome trên server này (container `custommp3-browser`, tối đa 1 GB RAM), máy nhận hình của trang và gửi lại chỗ bạn chạm.

- Link mặc định đặt trên máy, mục danh sách trong app Trình duyệt, hoặc trong Hub, Cài đặt.
- Hình cập nhật vài giây một lần, không có tiếng và không xem được video. Muốn nghe hoặc xem YouTube, dùng app YouTube của máy.
- Đăng nhập trên trang web được giữ lại trong thư mục `browser`. Chữ và mật khẩu gõ trên máy đi qua mạng nhà không mã hóa, nên đừng đăng nhập ngân hàng hay email chính ở đây.
- Nếu cổng 9322 đã có chương trình khác dùng, thêm `CM_WEB_PORT=9333` trước chữ `sh`.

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

- Mọi thứ nằm trong `/DATA/AppData/custommp3-server` (máy Linux khác: `/opt/custommp3-server`). Danh sách kênh TV ở `data/channels.json`. Mã những bài vừa nghe nằm ở `data/history.json`, dùng cho bảng feed.
- Mục Xem thêm lấy đài từ radio-browser.info và kênh TV từ danh sách công khai iptv-org. Đài và kênh do người khác vận hành, có thể ngừng phát.
- Mã 10 số chỉ dùng được trong mạng nhà hoặc qua Tailscale. Nhập sai 10 lần trong 10 phút thì phải chờ. Ai cũng tải được chương trình này, nhưng không có mã thì không dùng được server của bạn.
- Sau khi có mạng, máy gửi một gói đăng nhập duy nhất. Lần đầu ở nhà, máy dùng mã 10 số và nhận một khóa dài 32 byte. Từ ngoài nhà, server chỉ nhận khóa dài này. Mỗi yêu cầu sau đó chỉ kèm một chữ ký ngắn, dùng được một lần. Mã và khóa không được gửi đi ở dạng đọc được.
- Từ Internet, server chỉ trả lời máy đã đăng nhập, mọi thứ khác bị từ chối.
- Với port forwarding, nội dung nhạc và tên bài đang tìm đi qua HTTP không mã hóa. Tailscale Funnel hoặc tên miền có HTTPS thì được mã hóa.
- Khi chọn Mở cổng trên router, server hỏi địa chỉ mạng của nhà ở api.ipify.org mười phút một lần.
- YouTube hay thay đổi, nên yt-dlp được tải bản mới mỗi lần server khởi động, và server tự khởi động lại mỗi ngày một lần lúc máy không phát.
- Chỉ mở được nội dung công khai. Hãy tôn trọng bản quyền và điều khoản của YouTube, SoundCloud.

## Dành cho người viết chương trình

Thử không cần Internet: `pip install yt-dlp imageio-ffmpeg`, rồi `python test/test_server.py`. Cách máy và server tìm nhau nằm trong `app/link.py`.
