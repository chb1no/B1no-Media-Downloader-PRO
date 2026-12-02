# B1no Media Downloader PRO v1.1.0

Windows десктоп болон хөтөч өргөтгөл (Chrome / Edge Companion) хосолсон өндөр хурдны видео, аудио татагч.

## v1.1.0 Шинэчлэлт ба Боломжууд
* **B1no Media Companion (Chrome / Edge Extension):** Вэб хуудас дээр тоглож буй HLS (`.m3u8`, `master.txt`) болон MPEG-DASH (`.mpd`) урсгалуудыг автоматаар илрүүлж `127.0.0.1:17890` гүүрээр десктоп апп руу шууд илгээнэ.
* **Ухаалаг урсгал ялгалт (Smart Stream Filtering):**
  * Жинхэнэ бүтэн киноны урсгалыг `HLS MASTER` / `DASH` шошго, нягтрал (`1080p`, `720p`) болон үргэлжлэх хугацаатай нь жагсаалтын дээд талд ялгана.
  * Сурталчилгаа (`PROMO / AD`), хоосон `init-*.mp4` сегментүүд болон Widevine CENC (`DRM`) шифрлэлттэй урсгалуудыг урьдчилан таньж шүүнэ.
* **Header Forwarding:** Хөтчийн `Referer`, `Origin`, `User-Agent` толгойг яг хуулж дамжуулснаар token/session хамгаалалттай серверүүдээс тасалдалгүй татна.
* **Standalone Packaging & Non-Admin Support:** Nuitka болон Inno Setup ашиглан админ эрх нэхэхгүйгээр шууд ажиллах суулгагч (`B1no_Media_Downloader_PRO_v1.1.0_Setup.exe`).

## Суулгах ба Ашиглах Заавар
1. **Десктоп апп суулгах:** GitHub Releases хэсгээс `B1no_Media_Downloader_PRO_v1.1.0_Setup.exe` файлыг татаж суулгана.
2. **Хөтөч өргөтгөл холбох:**
   * Chrome эсвэл Edge хөтөч дээр `chrome://extensions` (эсвэл `edge://extensions`) хуудсыг нээнэ.
   * Баруун дээд буланд байрлах **Developer mode**-ийг асаана.
   * **Load unpacked** товчийг дарж програмын суулгагдсан хавтас доторх `browser_extension` хавтсыг сонгоно.
3. **Татах:** Вэб дээр видео тоглуулахад өргөтгөл дээр илэрсэн урсгалын тоо гарч ирэх ба `Send` эсвэл B1no апп дээрх `Download` товчийг дарж татна.

## Хөгжүүлэгчийн Санамж (Build from Source)
* Эх кодыг clone хийсний дараа `bin/` хавтас дотор `ffmpeg.exe` болон `deno.exe` файлуудыг байрлуулна (GitHub-ийн 100MB хязгаараас шалтгаалан репод ороогүй).
* Угсралтын дүрмийг `BUILD_RULES.md` файлаас харж, `build_release.bat` файлаар угсарна.
