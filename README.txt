# B1no Media Downloader PRO v1.1.0

Windows десктоп болон хөтөчийн өргөтгөл (Chrome/Edge Companion) бурэн хөргөтгөл нэгож хурдалаай видео, аудио татагЧ.

## v1.1.0 Шинэчлэлт ба Боломжууд
* **B1no Media Companion (Chrome / Edge Extension):** Вэб хуудас дээр тогложв буй HLS (`.m3u8`, `master.txt`) болон MPEG-DASH (`.mpd`) урсгалуудыг автоматаар илрөэлжв `127.0.0.1:17890` гүөрээр десктоп апп руу шууд илгээнэ.
* **Укаалаг урсгал ялгалт (Smart Stream Filtering):**
 * Жинхэнэйн бөтэн киноны урсгалыг `HLS MASTER` / `DASH` шошго, нягтрал (`1080p`, `720p`) болон өргөлжлэх хуѳацаатай нь жагсаалтын дээд талд ялгарна.
 * Сурталчилгаа (`PROMO / AD`), хоосон `init-*.mp4` сегментүөд болон Widevine CENC (`DRM`) шифрлэлттай урсгалуудыг урьдпчилйн таньж ш�ʿнэ.
* **Header Forwarding:** Хөтжийн `Referer`, `Origin`, `User-Agent` толгойг яг хуулж дамжуулснаар token/session хамгаалалттай сервер�ʿдээс тасалдалгүй татна.
* **Standalone Packaging & Non-Admin Support:** Nuitka болон Inno Setup ашиглан админ эрх нэхэхөэйгээр шууд ажиллах суулгагЧ (`B1no_Media_Downloader_PRO_v1.1.0_Setup.exe`).

## Суулгах ба Ашиглах Заавар
1. **Desktop апп суулгах:** GitHub Releases хэсэгээс `B1no_Media_Downloader_PRO_v1.1.0_Setup.exe` файлыг татад суулгана.
2. **Хөтөч өргөтгөл холбох:**
 * Chrome эсвэл Edge Хөтжийн `chrome://extensions` (эсвэл `edge://extensions`) хуудсыг нээнэкуэнэ.
 * Баруун дээд буланд байрылаглх **Developer mode**-ийг асаана.
 * **Load unpacked** товчийг дарж програмын суулгагдснан хавтас доторх `browser_extension` хавтсыг сонгоно.
3. **Татах:**4$�эб дээр видео тоглуулагхад ЩргӇтөл дээр илэрсэн урсгалын тоо гарч ирэх ба `Send` эсвэл B1no апп дээрх `Download` довчийг дарж татна.

## ХΥгжʿүлэгчийн Санамж (Build from Source)
* Эх кодыг clone хийсний дараа `bin/` хавтас дотор `ffmpeg.exe` болон `deno.exe` файлуудыг байрылуулна (GitHub-ийн 100MB хязгаарас шалтаалаан репод ороогүй).
* Угсралтын дөрмийг `BUILD_RULES.md` файлаас харж, `build_release.bat` файлаар угсарна.

