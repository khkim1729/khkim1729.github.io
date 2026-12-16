import functools
import http.server
import json
import socket
import subprocess
import threading
import time
import unittest
import urllib.request
from urllib.parse import parse_qs, urlparse
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FIREFOX = Path("/snap/firefox/current/usr/lib/firefox/firefox")
GECKODRIVER = Path("/snap/firefox/current/usr/lib/firefox/geckodriver")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    request_counts = {}

    def log_message(self, _format, *_args):
        pass

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/tests/fixtures/portfolio-live-api":
            mode = parse_qs(parsed.query).get("mode", [""])[0]
            key = mode or "default"
            self.request_counts[key] = self.request_counts.get(key, 0) + 1
            attempt = self.request_counts[key]
            if mode == "slow":
                time.sleep(5.25)
            if mode == "retry" and attempt <= 2:
                self.send_response(503)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok":false,"error":"temporary"}')
                return
            payload = {
                "ok": True,
                "sheet": "WEB_Publications",
                "count": 1,
                "data": [{
                    "Pub_ID": "PUB-REMOTE-001",
                    "Year": "2027",
                    "Title": f"Remote {mode} publication",
                    "Venue_Name": "Remote Venue",
                    "Authors": "Kyeonghun Kim",
                    "Spacer": "",
                    "Project_Link": "",
                    "GDrive_Link": "",
                    "arXiv_Link": "",
                    "Paper_Link": "",
                    "Venue_Link": "",
                    "Code": "",
                    "Model": "",
                    "Poster_Link": "",
                    "Slides_Link": "https://example.test/slides",
                    "Presentation_Video": "https://example.test/presentation",
                    "Cite": "",
                    "In Google Scholar": "",
                    "Cited at Least Once": "",
                    "Notes": "",
                    "Remarks": "",
                }],
            }
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()


@unittest.skipUnless(FIREFOX.exists() and GECKODRIVER.exists(), "Firefox WebDriver is unavailable")
class BrowserSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.web_port = free_port()
        cls.web_server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", cls.web_port), functools.partial(QuietHandler, directory=str(ROOT))
        )
        threading.Thread(target=cls.web_server.serve_forever, daemon=True).start()
        cls.driver_port = free_port()
        cls.driver = subprocess.Popen(
            [str(GECKODRIVER), "--port", str(cls.driver_port)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        cls.driver_url = f"http://127.0.0.1:{cls.driver_port}"
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                cls.request("GET", "/status")
                break
            except Exception:
                time.sleep(.1)
        response = cls.request("POST", "/session", {"capabilities": {"alwaysMatch": {
            "browserName": "firefox", "moz:firefoxOptions": {"binary": str(FIREFOX), "args": ["-headless"]}
        }}})
        cls.session_id = response["value"]["sessionId"]
        cls.request("POST", f"/session/{cls.session_id}/timeouts", {"script": 30000})

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "session_id", None):
            cls.request("DELETE", f"/session/{cls.session_id}")
        cls.driver.terminate()
        cls.web_server.shutdown()

    @classmethod
    def request(cls, method, path, payload=None):
        data = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request(
            cls.driver_url + path, data=data, method=method,
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        with urllib.request.urlopen(request, timeout=35) as response:
            body = response.read()
        return json.loads(body) if body else {}

    def execute(self, script):
        return self.request(
            "POST", f"/session/{self.session_id}/execute/async", {"script": script, "args": []}
        )["value"]

    def test_fallback_renders_count_actions_media_and_korean(self):
        self.request("POST", f"/session/{self.session_id}/url", {
            "url": f"http://127.0.0.1:{self.web_port}/tests/fixtures/portfolio-render.html"
        })
        result = self.execute("""
          const done = arguments[arguments.length - 1];
          const deadline = Date.now() + 10000;
          (function poll() {
            const cards = [...document.querySelectorAll('.publication-card')];
            const text = document.body.innerText;
            if (cards.length && text.includes('Two Papers Accepted to NeurIPS 2026')) {
              done({
                cards: cards.length,
                count: document.querySelector('[data-publication-count]').innerText,
                labels: [...document.querySelectorAll('.publication-card .portfolio-chip')].map(x => x.innerText),
                presentationLinks: [...document.querySelectorAll('.publication-card .portfolio-chip')]
                  .filter(x => x.innerText === 'Presentation')
                  .map(x => ({href: x.href, target: x.target, rel: x.rel})),
                cvLabels: [...document.querySelectorAll('[data-cv-download]')].map(x => x.innerText),
                cvLinks: [...document.querySelectorAll('[data-cv-download]')].map(x => ({
                  language: x.dataset.cvDownload, href: x.href, target: x.target, rel: x.rel
                })),
                researchMetrics: [...document.querySelectorAll('.cv-research-metric')].map(x => ({
                  title: x.querySelector('span').innerText,
                  count: x.querySelector('strong').innerText,
                  label: x.querySelector('small').innerText
                })),
                images: document.querySelectorAll('.cv-entry-media img').length,
                text
              });
            } else if (Date.now() > deadline) done({error: text});
            else setTimeout(poll, 100);
          })();
        """)
        self.assertNotIn("error", result)
        self.assertIn(str(result["cards"]), result["count"])
        self.assertIn("GDrive", result["labels"])
        self.assertIn("Presentation", result["labels"])
        self.assertTrue(result["presentationLinks"])
        self.assertTrue(all(link["target"] == "_blank" for link in result["presentationLinks"]))
        self.assertTrue(all("noopener" in link["rel"] for link in result["presentationLinks"]))
        self.assertEqual(["📄 Download CV (English PDF)", "📄 Download CV (Korean PDF)"], result["cvLabels"])
        self.assertEqual(["en", "ko"], [link["language"] for link in result["cvLinks"]])
        self.assertTrue(all(link["target"] == "_blank" for link in result["cvLinks"]))
        self.assertTrue(all("noopener" in link["rel"] for link in result["cvLinks"]))
        self.assertIn("1U5ENrltXZDs5EobbmH_y6YenByKtdjZx", result["cvLinks"][0]["href"])
        self.assertIn("1UPX3vLzKza-hmvgMHZKkdo47UIrC-MHz", result["cvLinks"][1]["href"])
        self.assertGreaterEqual(result["images"], 2)
        self.assertIn("Research Highlights", result["text"])
        self.assertIn("Research at a Glance", result["text"])
        self.assertEqual(9, len(result["researchMetrics"]))
        self.assertIn({"title": "NeurIPS 2026", "count": "2", "label": "Accepted papers"}, result["researchMetrics"])
        self.assertIn({"title": "APCCAS", "count": "4", "label": "Including one oral paper"}, result["researchMetrics"])
        self.assertNotIn("Research portfolio also includes", result["text"])
        self.assertIn("Volunteering & Giving", result["text"])
        self.assertIn("Aug. 27, 2026", result["text"])
        self.assertNotIn("Lectures & Teaching", result["text"])

        media = self.execute("""
          const done = arguments[arguments.length - 1];
          document.querySelector('[data-cv-media]').click();
          setTimeout(() => done({
            hidden: document.querySelector('[data-portfolio-media-modal]').hidden,
            src: document.querySelector('[data-portfolio-media-image]').getAttribute('src'),
            bodyLocked: document.body.classList.contains('portfolio-media-modal-open')
          }), 50);
        """)
        self.assertFalse(media["hidden"])
        self.assertTrue(media["src"].startswith("/assets/img/portfolio/"))
        self.assertTrue(media["bodyLocked"])

        media_closed = self.execute("""
          const done = arguments[arguments.length - 1];
          document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
          setTimeout(() => done(document.querySelector('[data-portfolio-media-modal]').hidden), 50);
        """)
        self.assertTrue(media_closed)

        korean = self.execute("""
          const done = arguments[arguments.length - 1];
          localStorage.setItem('language', 'kr');
          document.dispatchEvent(new CustomEvent('portfolio:languagechange'));
          setTimeout(() => done({
            text: document.body.innerText,
            cvLabels: [...document.querySelectorAll('[data-cv-download]')].map(x => x.innerText),
            researchMetrics: [...document.querySelectorAll('.cv-research-metric')].map(x => ({
              title: x.querySelector('span').innerText,
              count: x.querySelector('strong').innerText,
              label: x.querySelector('small').innerText
            }))
          }), 200);
        """)
        self.assertIn("연구 하이라이트", korean["text"])
        self.assertIn("연구 성과 한눈에 보기", korean["text"])
        self.assertEqual(9, len(korean["researchMetrics"]))
        self.assertIn({"title": "NeurIPS 2026", "count": "2", "label": "채택 논문"}, korean["researchMetrics"])
        self.assertIn("봉사 및 나눔", korean["text"])
        self.assertNotIn("강의 및 교육", korean["text"])
        self.assertEqual(["📄 영문 이력서 열기 (PDF)", "📄 한글 이력서 열기 (PDF)"], korean["cvLabels"])

    def test_research_entries_render_all_lab_photos_in_the_existing_modal(self):
        self.request("POST", f"/session/{self.session_id}/url", {
            "url": f"http://127.0.0.1:{self.web_port}/tests/fixtures/portfolio-render.html"
        })
        result = self.execute("""
          const done = arguments[arguments.length - 1];
          const deadline = Date.now() + 5000;
          (function poll() {
            const section = document.querySelector('#research');
            const text = section?.innerText || '';
            const media = [...(section?.querySelectorAll('[data-cv-media]') || [])];
            if (text.includes('AISE Lab') && text.includes('iMoCap Lab') && text.includes('APC Lab') && media.length === 3) {
              media[2].click();
              setTimeout(() => done({
                entries: section.querySelectorAll('.cv-entry').length,
                media: media.map(node => node.dataset.cvMedia),
                modalSrc: document.querySelector('[data-portfolio-media-image]').getAttribute('src'),
                text
              }), 50);
            } else if (Date.now() > deadline) done({error: text, media: media.length});
            else setTimeout(poll, 50);
          })();
        """)
        self.assertNotIn("error", result)
        self.assertEqual(4, result["entries"])
        self.assertEqual(3, len(result["media"]))
        self.assertIn("2019-ksae-team-sv-bronze", result["modalSrc"])
        self.assertTrue("the Bronze Award" in result["text"] or "동상" in result["text"])
        self.assertIn("Jetson Thor", result["text"])
        self.assertIn("RTX 5090", result["text"])

    def test_cv_history_renders_canonical_lectures_award_and_patent_media(self):
        self.request("POST", f"/session/{self.session_id}/url", {
            "url": f"http://127.0.0.1:{self.web_port}/tests/fixtures/cv-history-render.html"
        })
        result = self.execute("""
          const done = arguments[arguments.length - 1];
          const deadline = Date.now() + 5000;
          (function poll() {
            const text = document.body.innerText;
            const media = document.querySelector('#awards .cv-inline-media[data-cv-media*="2019-ksae"]');
            if (text.includes('Generative AI for workplace productivity and public administration') && media) {
              done({text, lectures: document.querySelectorAll('#lectures .cv-entry').length,
                lecturePeriods: [...document.querySelectorAll('#lectures .cv-entry h3 span')].map(x => x.innerText),
                awardImage: media.dataset.cvMedia,
                awardCards: document.querySelectorAll('#awards .cv-entry-media').length});
            } else if (Date.now() > deadline) done({error: text});
            else setTimeout(poll, 50);
          })();
        """)
        self.assertNotIn("error", result)
        self.assertEqual(17, result["lectures"])
        self.assertEqual([
            "Mar. 2, 2018 – Present", "Nov. 24, 2026 and Nov. 25, 2026",
            "Nov. 13, 2026", "Nov. 3, 2026", "Oct. 30, 2026 – Nov. 2, 2026",
            "Oct. 28, 2026 – Oct. 30, 2026", "Oct. 23, 2026",
            "Aug. 29, 2026 and Sep. 1, 2026", "Jun. 1, 2024 – Aug. 30, 2026",
            "Jul. 1, 2026", "Apr. 21, 2026", "Oct. 5, 2023 – Dec. 30, 2025",
            "Apr. 25, 2025", "Aug. 23, 2020 – Feb. 16, 2024",
            "Dec. 5, 2023 – Dec. 7, 2023", "Jun. 8, 2023 – Aug. 30, 2023",
            "Dec. 10, 2017 – Jun. 17, 2021",
        ], result["lecturePeriods"])
        self.assertIn("2019 KSAE Formula Student EV Division Bronze Award", result["text"])
        self.assertIn("Aug. 27, 2026", result["text"])
        self.assertEqual("/assets/img/portfolio/awards/2019-ksae-team-sv-bronze.png", result["awardImage"])
        self.assertEqual(0, result["awardCards"])

        modal = self.execute("""
          const done = arguments[arguments.length - 1];
          document.querySelector('#awards .cv-inline-media').click();
          setTimeout(() => done({
            hidden: document.querySelector('[data-portfolio-media-modal]').hidden,
            src: document.querySelector('[data-portfolio-media-image]').getAttribute('src')
          }), 50);
        """)
        self.assertFalse(modal["hidden"])
        self.assertIn("2019-ksae-team-sv-bronze", modal["src"])

    def test_cached_sheet_cannot_remove_patent_registration_date(self):
        base_url = f"http://127.0.0.1:{self.web_port}/tests/fixtures/cv-history-render.html"
        self.request("POST", f"/session/{self.session_id}/url", {"url": base_url})
        cached = self.execute("""
          const done = arguments[arguments.length - 1];
          fetch('/assets/data/cv-content.json').then(response => response.json()).then(rows => {
            const patent = rows.find(row => row.content_id === 'CV_PAT_001');
            patent.period_en = 'Registered';
            patent.period_ko = '등록 완료';
            patent.description_en = 'Registration No.: 10-3010471-0000';
            patent.description_ko = '특허등록번호: 10-3010471-0000';
            rows.push({
              content_id: 'CV_LEC_099', section_id: 'lectures',
              section_title_en: 'Lectures & Teaching', section_title_ko: '강의 및 교육',
              entry_type: 'entry', title_en: 'New Sheet Lecture', title_ko: '신규 시트 강의',
              subtitle_en: 'Added directly in Google Sheets', subtitle_ko: '구글시트에서 직접 추가',
              period_en: 'Jan. 15, 2027', period_ko: '2027년 1월 15일',
              sort_date: '2027-01-15', description_en: 'Remote row', description_ko: '원격 행',
              display_order: '509', is_visible: 'TRUE'
            });
            sessionStorage.setItem('portfolio-sheet-v6:CV_Content', JSON.stringify({rows}));
            done(true);
          });
        """)
        self.assertTrue(cached)
        self.request("POST", f"/session/{self.session_id}/url", {"url": base_url + "?keep-cache=1"})
        result = self.execute("""
          const done = arguments[arguments.length - 1];
          const deadline = Date.now() + 5000;
          (function poll() {
            const patentText = document.querySelector('#patents')?.innerText || '';
            const lectureText = document.querySelector('#lectures')?.innerText || '';
            if (patentText.includes('Registration date: Aug. 27, 2026') && lectureText.includes('Jan. 15, 2027')) {
              done({patentText, lectureText});
            } else if (Date.now() > deadline) done({patentText, lectureText});
            else setTimeout(poll, 50);
          })();
        """)
        self.assertIn("Registration date: Aug. 27, 2026", result["patentText"])
        self.assertNotIn("Registered\nRegistered", result["patentText"])
        self.assertIn("New Sheet Lecture", result["lectureText"])
        self.assertIn("Jan. 15, 2027", result["lectureText"])

    def test_slow_remote_sheet_shows_saved_content_without_loading_indicator_then_updates(self):
        QuietHandler.request_counts["slow"] = 0
        self.request("POST", f"/session/{self.session_id}/url", {
            "url": f"http://127.0.0.1:{self.web_port}/tests/fixtures/portfolio-live-render.html?mode=slow&clear=1"
        })
        saved = self.execute("""
          const done = arguments[arguments.length - 1];
          const deadline = Date.now() + 2000;
          (function poll() {
            const cards = document.querySelectorAll('.publication-card');
            const status = document.querySelector('[data-portfolio-sync-status]');
            if (cards.length > 1) {
              done({cards: cards.length, status: status?.dataset.state || '', text: document.body.innerText});
            } else if (Date.now() > deadline) {
              done({error: document.body.innerText});
            } else setTimeout(poll, 25);
          })();
        """)
        self.assertNotIn("error", saved)
        self.assertEqual("", saved["status"])
        self.assertNotIn("Syncing the latest content", saved["text"])

        updated = self.execute("""
          const done = arguments[arguments.length - 1];
          const deadline = Date.now() + 10000;
          (function poll() {
            const title = document.querySelector('.publication-card h3')?.innerText || '';
            if (title === 'Remote slow publication') {
              const chips = [...document.querySelectorAll('.publication-card .portfolio-chip')];
              done({
                title,
                count: document.querySelector('[data-publication-count]').innerText,
                labels: chips.map(chip => chip.innerText),
                presentation: chips
                  .filter(chip => chip.innerText === 'Presentation')
                  .map(chip => ({href: chip.href, target: chip.target, rel: chip.rel}))
              });
            } else if (Date.now() > deadline) {
              done({error: document.body.innerText});
            } else setTimeout(poll, 50);
          })();
        """)
        self.assertNotIn("error", updated)
        self.assertEqual("1 publication", updated["count"])
        self.assertEqual(["Slides", "Presentation"], updated["labels"])
        self.assertEqual("https://example.test/presentation", updated["presentation"][0]["href"])
        self.assertEqual("_blank", updated["presentation"][0]["target"])
        self.assertIn("noopener", updated["presentation"][0]["rel"])

    def test_same_tab_navigation_reuses_session_snapshot_without_refetch(self):
        QuietHandler.request_counts["session"] = 0
        first_url = (
            f"http://127.0.0.1:{self.web_port}/tests/fixtures/portfolio-live-render.html"
            "?mode=session&clear=1"
        )
        self.request("POST", f"/session/{self.session_id}/url", {"url": first_url})
        first = self.execute("""
          const done = arguments[arguments.length - 1];
          const deadline = Date.now() + 5000;
          (function poll() {
            const title = document.querySelector('.publication-card h3')?.innerText || '';
            if (title === 'Remote session publication') done({title});
            else if (Date.now() > deadline) done({error: document.body.innerText});
            else setTimeout(poll, 25);
          })();
        """)
        self.assertNotIn("error", first)
        self.assertEqual(1, QuietHandler.request_counts["session"])

        second_url = (
            f"http://127.0.0.1:{self.web_port}/tests/fixtures/portfolio-live-render.html"
            "?mode=session&visit=2"
        )
        self.request("POST", f"/session/{self.session_id}/url", {"url": second_url})
        second = self.execute("""
          const done = arguments[arguments.length - 1];
          setTimeout(() => done({
            title: document.querySelector('.publication-card h3')?.innerText || '',
            status: document.querySelector('[data-portfolio-sync-status]')?.dataset.state || ''
          }), 800);
        """)
        self.assertEqual("Remote session publication", second["title"])
        self.assertEqual("", second["status"])
        self.assertEqual(1, QuietHandler.request_counts["session"])

    def test_failed_remote_sheet_offers_retry_and_recovers_without_reload(self):
        QuietHandler.request_counts["retry"] = 0
        self.request("POST", f"/session/{self.session_id}/url", {
            "url": f"http://127.0.0.1:{self.web_port}/tests/fixtures/portfolio-live-render.html?mode=retry&clear=1"
        })
        failed = self.execute("""
          const done = arguments[arguments.length - 1];
          const deadline = Date.now() + 5000;
          (function poll() {
            const status = document.querySelector('[data-portfolio-sync-status]');
            const retry = status?.querySelector('[data-portfolio-sync-retry]');
            if (status?.dataset.state === 'error' && retry) {
              done({state: status.dataset.state, text: status.innerText});
            } else if (Date.now() > deadline) {
              done({error: document.body.innerText});
            } else setTimeout(poll, 25);
          })();
        """)
        self.assertNotIn("error", failed)
        self.assertIn("saved version", failed["text"].lower())

        recovered = self.execute("""
          const done = arguments[arguments.length - 1];
          document.querySelector('[data-portfolio-sync-retry]').click();
          const deadline = Date.now() + 5000;
          (function poll() {
            const title = document.querySelector('.publication-card h3')?.innerText || '';
            if (title === 'Remote retry publication') done({title});
            else if (Date.now() > deadline) done({error: document.body.innerText});
            else setTimeout(poll, 25);
          })();
        """)
        self.assertNotIn("error", recovered)

    def test_apps_script_learning_video_adapter_extracts_only_rich_text_links(self):
        self.request("POST", f"/session/{self.session_id}/url", {
            "url": f"http://127.0.0.1:{self.web_port}/tests/fixtures/apps-script-learning-videos.html"
        })
        result = self.execute("""
          const done = arguments[arguments.length - 1];
          const deadline = Date.now() + 10000;
          (function poll() {
            if (window.adapterResult) done(window.adapterResult);
            else if (window.adapterError) done({error: window.adapterError});
            else if (Date.now() > deadline) done({error: 'adapter timeout'});
            else setTimeout(poll, 50);
          })();
        """)
        self.assertNotIn("error", result)
        self.assertEqual(5, len(result))
        self.assertEqual(
            ["beta", "beta", "beta", "lambda", "lambda"],
            [row["series"] for row in result],
        )
        self.assertEqual(
            [
                "Beta Foundations", "Routing lecture", "Vision lecture",
                "https://youtu.be/CCCCCCCCCCC", "https://example.com/reading",
            ],
            [row["title"] for row in result],
        )
        self.assertEqual([1, 2, 3, 4, 5], [row["display_order"] for row in result])
        expected_keys = {
            "series", "series_label_en", "series_label_ko", "title", "url", "display_order"
        }
        self.assertTrue(all(set(row) == expected_keys for row in result))
        self.assertNotIn("Private Notes", json.dumps(result))

    def test_learning_video_gallery_groups_and_opens_safe_modal(self):
        self.request("POST", f"/session/{self.session_id}/url", {
            "url": f"http://127.0.0.1:{self.web_port}/tests/fixtures/learning-videos-render.html"
        })
        result = self.execute("""
          const done = arguments[arguments.length - 1];
          const deadline = Date.now() + 10000;
          (function poll() {
            const cards = [...document.querySelectorAll('.learning-video-card')];
            if (cards.length === 3 && window.LearningVideos) {
              done({
                cards: cards.length,
                headings: [...document.querySelectorAll('.learning-video-series h2')].map(x => x.textContent),
                text: document.body.innerText,
                injectedImages: document.querySelectorAll('.learning-video-card h3 img').length,
                thumbnails: [...document.querySelectorAll('.learning-video-thumbnail img')].map(x => x.src),
                externalLinks: [...document.querySelectorAll('.learning-video-external')].map(x => x.href),
                filters: [...document.querySelectorAll('.learning-video-filter')].map(x => x.textContent.trim()),
                count: document.querySelector('.learning-video-count')?.textContent || '',
                malformed: window.LearningVideos.youtubeVideoId('https://youtu.be/short')
              });
            } else if (Date.now() > deadline) done({error: document.body.innerText, cards: cards.length});
            else setTimeout(poll, 50);
          })();
        """)
        self.assertNotIn("error", result)
        self.assertEqual(3, result["cards"])
        self.assertEqual(["Beta Learning", "Lambda Course"], result["headings"])
        self.assertIn("<img src=x onerror=alert(1)>", result["text"])
        self.assertEqual(0, result["injectedImages"])
        self.assertEqual(2, len(result["thumbnails"]))
        self.assertTrue(all("i.ytimg.com/vi/" in url for url in result["thumbnails"]))
        self.assertEqual(1, len(result["externalLinks"]))
        self.assertIn("example.com/paper-review", result["externalLinks"][0])
        self.assertEqual(["All 3", "Beta Learning 2", "Lambda Course 1"], result["filters"])
        self.assertEqual("3 videos", result["count"])
        self.assertIsNone(result["malformed"])

        opened = self.execute("""
          const done = arguments[arguments.length - 1];
          document.querySelector('[data-video-id]').click();
          setTimeout(() => done({
            hidden: document.querySelector('[data-learning-video-modal]').hidden,
            src: document.querySelector('[data-learning-video-player] iframe').src,
            title: document.querySelector('[data-learning-video-modal-title]').textContent
          }), 100);
        """)
        self.assertFalse(opened["hidden"])
        self.assertIn("youtube-nocookie.com/embed/AAAAAAAAAAA", opened["src"])
        self.assertEqual("ML Foundations <img src=x onerror=alert(1)>", opened["title"])

        closed = self.execute("""
          const done = arguments[arguments.length - 1];
          document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
          setTimeout(() => done({
            hidden: document.querySelector('[data-learning-video-modal]').hidden,
            frames: document.querySelectorAll('[data-learning-video-player] iframe').length
          }), 100);
        """)
        self.assertTrue(closed["hidden"])
        self.assertEqual(0, closed["frames"])

        korean = self.execute("""
          const done = arguments[arguments.length - 1];
          localStorage.setItem('language', 'kr');
          document.dispatchEvent(new CustomEvent('portfolio:languagechange'));
          setTimeout(() => done([...document.querySelectorAll('.learning-video-series h2')].map(x => x.textContent)), 150);
        """)
        self.assertEqual(["베타러닝", "람다코스"], korean)

    def test_projects_filter_counts_and_bilingual_detail_gallery(self):
        self.request("POST", f"/session/{self.session_id}/url", {
            "url": (
                f"http://127.0.0.1:{self.web_port}/tests/fixtures/projects-render.html"
                "?project=document-validation"
            )
        })
        result = self.execute("""
          const done = arguments[arguments.length - 1];
          const deadline = Date.now() + 10000;
          (function poll() {
            const cards = [...document.querySelectorAll('.portfolio-project-card')];
            const detail = document.querySelector('[data-portfolio-project-detail]');
            if (cards.length === 17 && detail?.innerText.includes('Lightweight Document Validation')) {
              done({
                cards: cards.length,
                filters: [...document.querySelectorAll('.project-filter')].map(x => x.innerText.trim()),
                titles: cards.map(x => x.querySelector('h2').innerText),
                dates: cards.map(x => x.dataset.projectSortDate),
                cardImages: cards.filter(x => x.querySelector('img')).length,
                detailImages: detail.querySelectorAll('img').length,
                detailImageSources: [...detail.querySelectorAll('img')].map(x => x.getAttribute('src')),
                metrics: [...detail.querySelectorAll('.project-scope-metric')].map(x => x.innerText),
                role: detail.querySelector('.project-role-callout')?.innerText || '',
                detailText: detail.innerText
              });
            } else if (Date.now() > deadline) {
              done({error: document.body.innerText, cards: cards.length});
            } else setTimeout(poll, 50);
          })();
        """)
        self.assertNotIn("error", result)
        self.assertEqual(17, result["cards"])
        self.assertEqual(sorted(result["dates"], reverse=True), result["dates"])
        self.assertEqual(
            [
                "FBI: A Framework for Benchmark Integrity",
                "Auditing Correlated Failures in Medical Segmentation",
                "Auditing Capsule Vision 2024",
                "Hierarchy-Aware Preference Optimization for Safe Korean SLMs",
            ],
            result["titles"][:4],
        )
        self.assertEqual(17, result["cardImages"])
        self.assertGreaterEqual(result["detailImages"], 2)
        self.assertEqual(len(result["detailImageSources"]), len(set(result["detailImageSources"])))
        self.assertGreaterEqual(len(result["metrics"]), 3)
        self.assertIn("5", " ".join(result["metrics"]))
        self.assertIn("My Role", result["role"])
        self.assertEqual(
            [
                "All 17", "Medical AI 8", "Computer Vision 11", "GenAI 6",
                "LLM & NLP 5", "Document AI 4", "ML & DL 14",
                "Software 5", "Research 14",
            ],
            result["filters"],
        )
        self.assertIn("File, Format & Report Validation", result["detailText"])
        self.assertIn("OCR & Text Validation", result["detailText"])

        filtered = self.execute("""
          const done = arguments[arguments.length - 1];
          const button = [...document.querySelectorAll('.project-filter')]
            .find(x => x.dataset.projectCategory === 'Document AI');
          button.click();
          setTimeout(() => done({
            visible: [...document.querySelectorAll('.portfolio-project-card')]
              .filter(x => !x.hidden).length,
            summary: document.querySelector('[data-project-filter-count]').innerText
          }), 100);
        """)
        self.assertEqual(4, filtered["visible"])
        self.assertIn("4 projects", filtered["summary"])

        korean = self.execute("""
          const done = arguments[arguments.length - 1];
          localStorage.setItem('language', 'kr');
          document.dispatchEvent(new CustomEvent('portfolio:languagechange'));
          setTimeout(() => done(document.querySelector('[data-portfolio-project-detail]').innerText), 200);
        """)
        self.assertIn("라이트 문서 검증", korean)
        self.assertIn("파일·형식·결과 검증", korean)


if __name__ == "__main__":
    unittest.main()
