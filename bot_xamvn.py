import asyncio
import os
import io
from urllib.parse import urljoin
from bs4 import BeautifulSoup
import httpx
from PIL import Image
from dotenv import load_dotenv
from telegram import Update, InputMediaPhoto
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes
from telegram.error import RetryAfter

load_dotenv()
# Đọc token từ biến môi trường BOT_TOKEN trong file .env
BOT_TOKEN = os.getenv("BOT_TOKEN", "8654802505:AAEBNd8HvparzjqtK8HBViNlNo1oBtNuM4U")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
}

def make_progress_bar(percent: int, length: int = 10) -> str:
    percent = min(100, max(0, percent))
    filled = int(length * percent // 100)
    return f"[{'▓' * filled}{'░' * (length - filled)}] {percent}%"

async def fetch_page(client: httpx.AsyncClient, url: str) -> str | None:
    """Tải mã nguồn HTML của 1 trang cực nhanh"""
    try:
        resp = await client.get(url, headers=HEADERS, timeout=10.0, follow_redirects=True)
        return resp.text if resp.status_code == 200 else None
    except Exception:
        return None

import re

def parse_media_from_html(html: str, base_url: str):
    """Bóc tách TẤT CẢ ảnh và video kể cả lazy-load, attachments, proxy..."""
    soup = BeautifulSoup(html, "html.parser")
    images, videos = [], []

    posts = soup.select("article.message--post")
    for post in posts:
        # 1. QUÉT NỘI DUNG CHÍNH CỦA BÀI VIẾT (bbWrapper)
        body = post.select_one("div.bbWrapper")
        if body:
            for img in body.find_all("img"):
                # Quét tất cả các attribute chứa URL ảnh thực sự
                candidate_srcs = [
                    img.get("data-url"),
                    img.get("data-src"),
                    img.get("data-proxy-src"),
                    img.get("src")
                ]
                
                # Nếu có attribute srcset, lấy URL đầu tiên trong đó
                srcset = img.get("srcset")
                if srcset:
                    first_src = srcset.split(",")[0].split()[0]
                    candidate_srcs.append(first_src)

                for src in candidate_srcs:
                    if src and not src.startswith("data:image"):
                        # Bỏ qua icon cảm xúc / smilies / avatar
                        if "smilies" in src or "styles/default" in src or "avatars" in src:
                            continue
                        
                        full_url = urljoin(base_url, src)
                        if full_url not in images:
                            images.append(full_url)
                            break # Tìm được 1 URL hợp lệ cho thẻ img này thì dừng loop candidate

            # Quét Video / Embed trong bài
            for iframe in body.find_all("iframe"):
                src = iframe.get("src") or iframe.get("data-s9e-mediaembed-src")
                if src:
                    full_url = urljoin(base_url, src)
                    if full_url not in videos:
                        videos.append(full_url)

            for video in body.find_all("video"):
                # Thẻ <video> hoặc thẻ <source> bên trong
                v_src = video.get("src")
                if v_src:
                    full_url = urljoin(base_url, v_src)
                    if full_url not in videos:
                        videos.append(full_url)
                for source in video.find_all("source"):
                    s_src = source.get("src")
                    if s_src:
                        full_url = urljoin(base_url, s_src)
                        if full_url not in videos:
                            videos.append(full_url)

        # 2. QUÉT THÊM PHẦN ẢNH ĐÍNH KÈM (ATTACHMENTS) Ở CUỐI BÀI
        attachments = post.select("section.message-attachments, ul.attachmentList")
        for attach in attachments:
            # Lấy các thẻ <a> dẫn đến file ảnh đính kèm
            for a_tag in attach.find_all("a", href=True):
                href = a_tag.get("href")
                if href and ("/attachments/" in href or re.search(r'\.(jpg|jpeg|png|webp|gif)', href, re.I)):
                    full_url = urljoin(base_url, href)
                    if full_url not in images:
                        images.append(full_url)

            # Lấy các thẻ <img> xem trước trong phần đính kèm
            for img in attach.find_all("img"):
                src = img.get("data-src") or img.get("src")
                if src and not src.startswith("data:image"):
                    full_url = urljoin(base_url, src)
                    if full_url not in images:
                        images.append(full_url)

    return images, videos
    """Bóc tách ảnh/video từ HTML"""
    soup = BeautifulSoup(html, "html.parser")
    images, videos = [], []

    posts = soup.select("article.message--post")
    for post in posts:
        body = post.select_one("div.bbWrapper")
        if not body:
            continue

        # Lấy ảnh
        for img in body.find_all("img"):
            src = img.get("data-url") or img.get("src")
            if src and "smilies" not in src and not src.startswith("data:image"):
                full_url = urljoin(base_url, src)
                if full_url not in images:
                    images.append(full_url)

        # Lấy video / embed
        for iframe in body.find_all("iframe"):
            src = iframe.get("src") or iframe.get("data-s9e-mediaembed-src")
            if src:
                full_url = urljoin(base_url, src)
                if full_url not in videos:
                    videos.append(full_url)

        for video in body.find_all("video"):
            source = video.find("source")
            if source and source.get("src"):
                full_url = urljoin(base_url, source.get("src"))
                if full_url not in videos:
                    videos.append(full_url)

    return images, videos

async def download_and_process_image(client: httpx.AsyncClient, url: str) -> bytes | None:
    """Tải và dùng Pillow validate/convert ảnh sang JPEG chuẩn"""
    try:
        resp = await client.get(url, headers=HEADERS, timeout=10.0)
        if resp.status_code == 200 and resp.content:
            # Kiểm tra và xử lý định dạng ảnh bằng Pillow
            img = Image.open(io.BytesIO(resp.content))
            
            # Chuyển đổi định dạng nếu không phải RGB
            if img.mode in ("RGBA", "P"):
                img = img.convert("RGB")
            
            output_buffer = io.BytesIO()
            img.save(output_buffer, format="JPEG", quality=85)
            return output_buffer.getvalue()
    except Exception:
        return None  # Bỏ qua các link ảnh die hoặc HTML giả danh ảnh

async def scrape_media_fast(start_url: str, status_msg):
    async with httpx.AsyncClient(verify=False) as client:
        first_page_html = await fetch_page(client, start_url)
        if not first_page_html:
            return "⚠️ Không thể kết nối tới trang web!"

        soup = BeautifulSoup(first_page_html, "html.parser")

        # 1. Lấy Tiêu đề & Tổng số trang
        title_tag = soup.select_one("h1.p-title-value")
        thread_title = title_tag.get_text(strip=True) if title_tag else "Không rõ tiêu đề"

        page_tags = soup.select("ul.pageNav-main li.pageNav-page a")
        total_pages = 1
        if page_tags:
            page_numbers = [int(tag.get_text(strip=True)) for tag in page_tags if tag.get_text(strip=True).isdigit()]
            if page_numbers:
                total_pages = max(page_numbers)

        # 2. Tạo danh sách URL các trang
        urls_to_scrape = [start_url]
        if total_pages > 1:
            base_thread_url = start_url.rstrip('/')
            for p in range(2, total_pages + 1):
                urls_to_scrape.append(f"{base_thread_url}/page-{p}")

        await status_msg.edit_text(f"⚡ Đã phát hiện {total_pages} trang. Đang cào dữ liệu song song...")

        # 3. Tải song song tất cả các trang
        semaphore = asyncio.Semaphore(5)

        async def fetch_with_sem(url):
            async with semaphore:
                return await fetch_page(client, url)

        tasks = [fetch_with_sem(u) for u in urls_to_scrape]
        pages_html = await asyncio.gather(*tasks)

        # 4. Gom dữ liệu
        all_images, all_videos = [], []
        for html in pages_html:
            if html:
                imgs, vids = parse_media_from_html(html, start_url)
                for img in imgs:
                    if img not in all_images:
                        all_images.append(img)
                for vid in vids:
                    if vid not in all_videos:
                        all_videos.append(vid)

        return {
            "title": thread_title,
            "total_pages": total_pages,
            "images": all_images,
            "videos": all_videos
        }

async def cao_bai(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if not msg or not context.args:
        await msg.reply_text("⚠️ Cú pháp: `/cao <URL>`", parse_mode="Markdown")
        return

    target_url = context.args[0]
    status_msg = await msg.reply_text("⚡ Đang cào dữ liệu tốc độ cao...")

    data = await scrape_media_fast(target_url, status_msg)

    if isinstance(data, str):
        await status_msg.edit_text(data)
        return

    images = data.get("images", [])
    videos = data.get("videos", [])

    if images or videos:
        summary_text = (
            f"⚡ **CÀO XONG SIÊU TỐC!**\n"
            f"📌 Tiêu đề: {data['title']}\n"
            f"📖 Số trang: {data['total_pages']}\n"
            f"🖼️ Tổng số ảnh: {len(images)}\n"
            f"🎬 Tổng số video: {len(videos)}\n"
            f"-----------------------------------\n"
            f"⏳ Đang tiến hành gửi file..."
        )
        await status_msg.edit_text(summary_text)

       # 1. GỬI ẢNH (Tải song song + Validate JPEG + Chống Flood)
        if images:
            await msg.reply_text(f"📸 **Đang tải và xử lý {len(images)} ảnh...**", parse_mode="Markdown")
            
            async with httpx.AsyncClient(verify=False, follow_redirects=True) as img_client:
                for i in range(0, len(images), 10):
                    chunk = images[i:i + 10]
                    
                    # Tải song song 10 ảnh cùng lúc
                    tasks = [download_and_process_image(img_client, url) for url in chunk]
                    downloaded_results = await asyncio.gather(*tasks)
                    
                    # Lọc lấy các file byte chuẩn JPEG
                    downloaded_photos = [img for img in downloaded_results if img is not None]

                    if not downloaded_photos:
                        continue

                    # Vòng lặp gửi album kèm RetryAfter
                    sent = False
                    while not sent:
                        try:
                            if len(downloaded_photos) == 1:
                                await msg.reply_photo(photo=downloaded_photos[0])
                            else:
                                media_group = [InputMediaPhoto(media=img_bytes) for img_bytes in downloaded_photos]
                                await msg.reply_media_group(media=media_group)
                            
                            sent = True
                            await asyncio.sleep(2.5) # Khoảng nghỉ chống Spam

                        except RetryAfter as e:
                            print(f"⚠️ Dính Flood limit, chờ {e.retry_after} giây...")
                            await asyncio.sleep(e.retry_after + 1)
                        except Exception as e:
                            print(f"❌ Lỗi gửi album: {e}")
                            sent = True

            # --- BÁO ĐÃ GỬI HẾT ẢNH TẠI ĐÂY ---
            await msg.reply_text(f"✅ **Đã gửi xong toàn bộ {len(images)} ảnh!**", parse_mode="Markdown")

        # 2. GỬI LINK VIDEO
        if videos:
            video_text = "🎬 **Danh sách Video/Media:**\n\n" + "\n".join(videos)
            for chunk_start in range(0, len(video_text), 3500):
                await msg.reply_text(video_text[chunk_start:chunk_start + 3500])
                await asyncio.sleep(0.5)

            # --- BÁO ĐÃ GỬI HẾT VIDEO/MEDIA (Tùy chọn) ---
            await msg.reply_text(f"✅ **Đã gửi xong toàn bộ {len(videos)} link video/media!**", parse_mode="Markdown")
            video_text = "🎬 **Danh sách Video/Media:**\n\n" + "\n".join(videos)
            for chunk_start in range(0, len(video_text), 3500):
                await msg.reply_text(video_text[chunk_start:chunk_start + 3500])
                await asyncio.sleep(0.5)
    else:
        await status_msg.edit_text("❌ Không tìm thấy media nào.")

if __name__ == "__main__":
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("cao", cao_bai))
    print("Bot tốc độ cao đang chạy...")
    app.run_polling()