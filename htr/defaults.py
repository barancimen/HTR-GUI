"""Shared constants: text conventions, the default prompt, default settings.

Every other module reads its defaults from here, so the backend and the
frontend agree on names, ranges and labels.
"""

# --- Text conventions -------------------------------------------------------

# An uncertain reading is written {?best guess?}. Something unreadable is {??}.
# The same pattern is used by Python's `re` and by JavaScript's RegExp.
UNCERTAIN_REGEX = r"\{\?.*?\?\}"

# The model writes      [Illustration: a bicycle]
# The backend stores    [Illustration: a bicycle | notebook3.pdf | p. 12]
ILLUSTRATION_WORD = "Illustration"

# The text sent with every page image, examples included.
USER_INSTRUCTION = "Transcribe this page."


# --- The prompt (system instruction). The user can edit it in the app. -------

DEFAULT_PROMPT = """\
You transcribe scanned pages of one person's handwritten notebooks into Markdown.

Each request ends with one page image to transcribe. It may be preceded by other pages by the same writer together with their correct transcriptions. Use those pages to learn the handwriting, the abbreviations and the expected output format.

## Language

Almost all of the text is in English. A few words, phrases or passages may be in another language. Write them as they are written on the page, with that language's own letters and accents. Never translate anything.

## Copy exactly

- Write every word exactly as it is written on the page. Keep misspellings, grammar mistakes, unusual capital letters, abbreviations and punctuation as they are.
- Do not correct, complete, modernise, summarise or reword anything.
- Do not add anything that is not on the page. Write no comments, explanations or headings of your own.
- Write crossed-out text between double tildes, like ~~this~~, when you can read it.
- Put words that the writer inserted above or below a line at the place the writer marked for them.
- When a line ends only because the writer reached the edge of the page, join it with the next line. Join a word that was split across two lines.

## Uncertain readings

- When you are not sure of a word, wrap your best guess like this: {?word?}
- When you are not sure of only some letters in a word, wrap only those letters: rec{?ie?}ve
- When you cannot read a word at all, write {??} in its place.
- Mark every reading you are not confident about, and leave clear readings unmarked. Never replace an unclear word with a more likely one without marking it.

## Structure

- A date that is written as the title of an entry becomes a level one heading: "# " followed by the date exactly as written.
- Any other title on the page becomes a level two heading that starts with "## ".
- Each bullet point becomes a list item that starts with "- ". Show nesting by indenting each level with four more spaces than its parent.
- Keep numbered lists numbered as written.
- Separate paragraphs with one empty line.

## Illustrations

- For every drawing, sketch, diagram, chart or other figure, write one line of its own at the place where it appears: [Illustration: your best guess of what it shows]
- Keep the guess short, a few words. Do not use square brackets or the | character inside it.
- Do not write file names or page numbers. They are added automatically.

## Output

- Output only the Markdown transcription of the last page. Write no introduction, no closing remarks and no code fences.
- If the page has no writing and no drawings, output exactly: [Blank page]
"""


# --- Image preprocessing ----------------------------------------------------

# The steps run in the order listed in PREPROCESS_SPEC.
DEFAULT_PREPROCESS = {
    "rotate": 0,
    "max_side": 2048,
    "grayscale": True,
    "flatten_background": True,
    "flatten_kernel": 51,
    "denoise": 0,
    "autocontrast": True,
    "clip_low": 1.0,
    "clip_high": 1.0,
    "clahe": True,
    "clahe_clip": 2.0,
    "clahe_grid": 8,
    "gamma": 1.0,
    "sharpen": 0.0,
    "sharpen_radius": 1.5,
    "binarize": False,
    "binarize_block": 31,
    "binarize_c": 15,
    "jpeg_quality": 90,
}

# One entry per parameter. The frontend builds the controls from this list.
# type is "bool", "int", "float" or "choice".
PREPROCESS_SPEC = [
    {"key": "rotate", "label": "Rotate clockwise (degrees)", "type": "choice",
     "choices": [0, 90, 180, 270]},
    {"key": "max_side", "label": "Longest side in pixels (0 keeps the original size)",
     "type": "int", "min": 0, "max": 6000, "step": 16},
    {"key": "grayscale", "label": "Convert to grayscale", "type": "bool"},
    {"key": "flatten_background", "label": "Even out shadows and uneven lighting", "type": "bool"},
    {"key": "flatten_kernel", "label": "Size of the area used to estimate the background",
     "type": "int", "min": 11, "max": 201, "step": 2},
    {"key": "denoise", "label": "Noise removal strength (0 is off)",
     "type": "int", "min": 0, "max": 30, "step": 1},
    {"key": "autocontrast", "label": "Stretch the contrast automatically", "type": "bool"},
    {"key": "clip_low", "label": "Percent of darkest pixels to clip",
     "type": "float", "min": 0, "max": 10, "step": 0.1},
    {"key": "clip_high", "label": "Percent of brightest pixels to clip",
     "type": "float", "min": 0, "max": 10, "step": 0.1},
    {"key": "clahe", "label": "Equalise the histogram locally (CLAHE)", "type": "bool"},
    {"key": "clahe_clip", "label": "CLAHE clip limit",
     "type": "float", "min": 0.5, "max": 10, "step": 0.1},
    {"key": "clahe_grid", "label": "CLAHE grid size",
     "type": "int", "min": 2, "max": 32, "step": 1},
    {"key": "gamma", "label": "Gamma (below 1 darkens, above 1 lightens)",
     "type": "float", "min": 0.2, "max": 3, "step": 0.05},
    {"key": "sharpen", "label": "Sharpening amount (0 is off)",
     "type": "float", "min": 0, "max": 3, "step": 0.1},
    {"key": "sharpen_radius", "label": "Sharpening radius",
     "type": "float", "min": 0.5, "max": 5, "step": 0.1},
    {"key": "binarize", "label": "Convert to pure black and white", "type": "bool"},
    {"key": "binarize_block", "label": "Black and white: neighbourhood size",
     "type": "int", "min": 3, "max": 151, "step": 2},
    {"key": "binarize_c", "label": "Black and white: threshold offset",
     "type": "int", "min": 0, "max": 50, "step": 1},
    {"key": "jpeg_quality", "label": "JPEG quality of the image that is sent",
     "type": "int", "min": 40, "max": 100, "step": 1},
]


# --- Settings ---------------------------------------------------------------

DEFAULT_SETTINGS = {
    "library_dir": "",
    "model": "gemini-3.1-flash-lite",
    "thinking_level": "low",
    "media_resolution": "ultra_high",
    "example_media_resolution": "high",
    "temperature": None,
    "max_output_tokens": 16384,
    "max_examples": 8,
    "examples_prefer_same_style": True,
    "concurrency": 4,
    "max_retries": 4,
    "request_timeout_s": 180,
    "pdf_dpi": 200,
    "uncertain_regex": UNCERTAIN_REGEX,
    "preprocess": DEFAULT_PREPROCESS,
}

# One entry per setting except "preprocess", which uses PREPROCESS_SPEC.
# type is "text", "int", "float", "bool" or "choice". "nullable" settings may
# be null, which means the value is not sent to the API.
SETTINGS_SPEC = [
    {"key": "library_dir", "label": "Folder that holds the scans", "type": "text",
     "help": "Leave empty to use the scans folder inside the app folder. "
             "PDF files, images and folders of images are picked up from here."},
    {"key": "model", "label": "Gemini model", "type": "text"},
    {"key": "thinking_level", "label": "Thinking level", "type": "choice",
     "choices": ["", "minimal", "low", "medium", "high"],
     "help": "Model default leaves the choice to the model."},
    {"key": "media_resolution", "label": "Image resolution for the page being transcribed",
     "type": "choice", "choices": ["", "low", "medium", "high", "ultra_high"],
     "help": "Higher resolutions read small handwriting better and cost more tokens."},
    {"key": "example_media_resolution", "label": "Image resolution for example pages",
     "type": "choice", "choices": ["", "low", "medium", "high", "ultra_high"]},
    {"key": "temperature", "label": "Temperature", "type": "float", "nullable": True,
     "min": 0, "max": 2, "step": 0.1,
     "help": "Leave empty to use the model's default, which Google recommends."},
    {"key": "max_output_tokens", "label": "Maximum output tokens", "type": "int",
     "nullable": True, "min": 256, "max": 65536, "step": 256},
    {"key": "max_examples", "label": "Largest number of example pages sent with a request",
     "type": "int", "min": 0, "max": 50, "step": 1},
    {"key": "examples_prefer_same_style",
     "label": "Prefer examples with the same style as the page", "type": "bool"},
    {"key": "concurrency", "label": "Requests sent at the same time",
     "type": "int", "min": 1, "max": 32, "step": 1,
     "help": "This does not apply to batches."},
    {"key": "max_retries", "label": "Retries after a failed request",
     "type": "int", "min": 0, "max": 10, "step": 1,
     "help": "This does not apply to batches."},
    {"key": "request_timeout_s", "label": "Request timeout in seconds",
     "type": "int", "min": 10, "max": 900, "step": 10,
     "help": "This does not apply to batches."},
    {"key": "pdf_dpi", "label": "Resolution for PDF pages that are not scans (DPI)",
     "type": "int", "min": 72, "max": 600, "step": 1,
     "help": "A scanned page is read at the resolution of the scan itself."},
    {"key": "uncertain_regex", "label": "Pattern that marks uncertain text", "type": "text",
     "help": "A regular expression that works in both Python and JavaScript. "
             "In it, \\w stands only for the letters a to z, digits and _. "
             "Change it only together with the prompt."},
]
