# Handwriting transcription

A local web app for transcribing scanned handwritten pages with Gemini and correcting the results by hand. The scan is shown on the left and the editable Markdown on the right.

## Starting it

```
./run.sh
```

The first run creates a Python environment in `.venv` and installs the packages in `requirements.txt`. Then open http://127.0.0.1:8000.

Set `HTR_PORT` to use another port. Set `HTR_HOST=0.0.0.0` to reach the app from another machine. The app has no login, so only do that on a network you trust.

## The Google credential

Paste an API key on the Settings page. It is stored in the file `.env` in this folder, which git ignores. You can also set `GEMINI_API_KEY` in the environment before starting. For Vertex AI, set `GOOGLE_GENAI_USE_VERTEXAI=true`, `GOOGLE_CLOUD_PROJECT` and `GOOGLE_CLOUD_LOCATION` instead.

The model is `gemini-3.1-flash-lite`. Google lists it for shutdown on 7 May 2027 and names `gemini-3.5-flash-lite` as the replacement. The model name is a setting.

## Where things are kept

| Folder | Contents |
| --- | --- |
| `scans/` | The scans. Another folder can be chosen on the Settings page. |
| `data/` | The database with all transcriptions (`htr.sqlite3`) and a cache of processed images. Back up the database. The cache can be deleted at any time. |
| `export/` | Markdown files written by "Write all documents to Markdown files". |

A PDF is one document. A folder of images is one document whose pages are the images in name order. A TIFF with several frames is one document. The app never changes or moves the scans.

## Working with it

1. Put scans into the scans folder, or upload them on the Documents page, and scan the folder.
2. Transcribe a few pages, open them, correct the text and tick "Corrected".
3. Tick "Use as an example" on corrected pages. They are sent along with every later request so the model learns the handwriting.
4. Give pages a style, such as "pencil" or "fast notes". The Examples page shows the model's error rate for each style, so you can add examples where it does badly. Corrected pages can be sent again to measure the error rate with the examples chosen now. That does not replace the corrected text.
5. Transcribe the rest from the Documents page. The Queue page shows progress and failures.

Every request to the model adds a version to the page. Versions can be compared, copied and deleted on the page.

### Batches

Tick "As a batch, at half price" next to the button that transcribes pages to send them through Google's Batch API. Google charges half the price, usually answers within a day and drops a batch after two days. Pages are sent up to 200 at a time. The Queue page lists the batches and can cancel them. The app fetches the answers while it runs, and can be stopped and started in between. "Transcribe again" on a page never uses a batch. Batches need a paid Gemini API key and do not work with Vertex AI.

## Moving around

The Documents page lists every document with its progress and a link that opens it where you left off. That is the page you last had open in it, or its first page that is not corrected yet. "Add scans" holds the upload form and the button that scans the folder again.

A document shows all its pages as a grid of numbered cells. A cell with only an outline is new, a shaded one is transcribed and a filled one is corrected. A small number counts the uncertain marks on the page and a star marks an example. You can filter the grid, show it with scans, and type a page number to open that page. Ticking cells brings up the actions for the selected pages.

On a page, the scan and the text fill the window side by side. The line above them has a list of all documents, the page number, which you can type over, and buttons for moving on. Previous and Next run on into the neighbouring document. "Settings" above the scan opens the image settings. "More" above the text opens the actions on versions, the details of the version and the full list of keys.

| Key | What it does |
| --- | --- |
| Alt+Page Down, Alt+Page Up | Go to the next or the previous page. |
| Ctrl+Enter | Mark the page as corrected and go to the next page to review. |
| Alt+Shift+Page Down | Go to the next page to review. |
| Alt+G | Type a page number. |
| Alt+Down, Alt+Up | Go to the next or the previous uncertain mark. |
| Alt+Enter | Accept the uncertain mark at the cursor and go to the next one. |

The address `#/doc/3/page/150` opens page 150 of document 3.

## Marks in the text

| Mark | Meaning | Regular expression |
| --- | --- | --- |
| `{?word?}` | The model was not sure of this reading. | `\{\?.*?\?\}` |
| `{??}` | The model could not read the word. | `\{\?\?\}` |
| `[Illustration: a bicycle \| notebook.pdf \| p. 12]` | A drawing, with the model's guess, the file and the page number. | `\[Illustration:[^\]]*\]` |

The Search page searches all pages with a regular expression. The prompt that asks the model for these marks can be edited on the Prompt page. If you change the marks there, change the pattern on the Settings page as well.

## Image processing

Each page is processed before it is sent: shadows are evened out, the contrast is stretched and the histogram is equalised locally. The values can be changed on a page with a live preview and saved for that page, for its document or as the default.

A scanned PDF page is read at the resolution of the scan itself and shrunk to the longest side in the image settings, which is 2048 pixels by default. The image is sent as a JPEG.

## Development

| Command | What it does |
| --- | --- |
| `.venv/bin/python -m pytest -q` | Runs the backend tests. |
| `npm run test:e2e` | Runs the browser tests in headless Chrome. |
| `npm run test:editor` | Runs the editor's tests. |
| `npm run build:editor` | Rebuilds `static/vendor/editor.js` from `editor-src/`. |
| `npm run screenshot` | Takes `screenshot.png` again. |

The Node commands need `npm install` once. Running the app does not need Node.

With `HTR_FAKE_MODEL=1` the app sends nothing to Google and returns made-up transcriptions. The tests use this. `HTR_DATA_DIR`, `HTR_LIBRARY_DIR`, `HTR_EXPORT_DIR` and `HTR_ENV_FILE` move the folders and the key file.

## The screenshot

`screenshot.png` is the picture of the page view that `README.md` shows. `npm run screenshot` takes it from the app in fake mode with made-up scans, so nothing is read from your own data. The first sample page is Alexander Grothendieck's 1971 "Hexenküche" sketch, a public-domain scan from Wikimedia Commons.

`tools/pre-commit` is a git hook that takes the picture again on every fifth commit and adds it to that commit. Git doesn't copy hooks along with a clone, so turn it on once in each clone, from the top folder:

```
ln -s ../../tools/pre-commit .git/hooks/pre-commit
```

Such a commit takes about 18 seconds longer. If the page hasn't changed, the picture comes out as the same file and the commit doesn't include it. If the picture can't be taken, the hook says so and the commit goes ahead. A commit of named files, as in `git commit FILE`, can't take a picture along.

## Code

| Path | Contents |
| --- | --- |
| `htr/defaults.py` | The default prompt, settings and image processing values. |
| `htr/imaging.py` | Loading pages and processing images. |
| `htr/textops.py` | The marks, the differences between versions and the error rate. |
| `htr/gemini.py` | The request to Gemini. |
| `htr/jobs.py` | The transcription queue. |
| `htr/batch.py` | Sending pages through the Batch API and fetching the answers. |
| `htr/app.py` | The HTTP API. Its reference is at `/docs` while the app runs. |
| `static/js/views/` | One module for each page of the interface. |
| `static/css/app.css` | Monochrome light and dark themes, shared page grid, forms, tables and the split scan and transcription workspace. |
