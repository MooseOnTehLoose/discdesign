# discdesign

Design and print everything for a burned audio CD:

| Piece | Size | Notes |
|---|---|---|
| Standard jewel case front: **folded booklet** | 240 × 120 mm, 2 sides | outside: back + front cover; inside: track list (one full-width column, going on to the right page when long) + credits/notes |
| Standard jewel case front: **single card** | 120 × 120 mm, 1 or 2 sides | instead of the booklet; optional track list on the back (seen inside the lid when the case is open) |
| Standard jewel case **tray card** | 151 × 118 mm | 138 mm back + two 6.5 mm spines with text |
| **Slim** jewel case insert | 240 × 120 mm | back panel (shows through the tray) + front, fold in half |
| **Avery 8692** disc labels | 4.65" discs, 2 per US Letter sheet | print-to-the-edge, curved or straight text, optional track list |
| **Printable discs** (Canon disc tray, e.g. TS702a) | 120 × 120 mm page per disc | the disc-label design printed straight onto inkjet-printable CDs |

All print-ready PDF output, with 3 mm bleed, crop marks and fold marks.

**Two albums at once** (command line only). Give `discdesign render` a second source and they
print together: both single front cards (and their backs) share one Letter/A4 sheet, and both
disc labels share one Avery 8692 sheet. Booklets, tray cards and slim inserts are laid out one
after another in the same PDF. Both albums use the first one's print settings.

## New Project

**New Project** (Ctrl+N, or drop an album folder on the window) sets up a CD in three steps:

1. **Import Album**: choose the folder; the track list, credits and cover art are read from it (see
   below). Correct the title, artist or year, and optionally look up credits and a biography online.
2. **Jewel Case**: *Regular* (clear tray), *Black* (black tray) or *Slim*. Regular and black cases
   take a folded booklet or a front card, plus the tray card; only a clear tray shows the tray card's
   inside, so only Regular offers to print it. A slim case gets the slim insert.
3. **Disc**: a plain CD-R with an Avery 8692 label, or a Verbatim matte or CMC glossy printable disc
   (sets the printable area and tone correction).

The bar at the bottom goes back and forwards, or straight to a step.

The preview then lists only the pieces that fit. Change the choices later on the Style page (*Jewel
Case*, *Disc Type*). Projects saved before this, and blank ones, list every piece until you choose.

**Open**, **Close** and **Save** (its arrow has *Save As…*), next to New Project, are for project files.

## Preferences

Main menu → *Preferences* (Ctrl+,) has the settings that aren't part of one project:

- **General**: light or dark, reopening the last project, the music folder, arrow key steps.
- **Keyboard Shortcuts**: click one and press the new keys (Backspace for none).
- **New Projects** and **New Project Style**: the case, disc and look new projects start with.
- **Printing**, **Disc Labels**, **Disc**, **Cutting**, **Burning**: printers, paper, marks,
  alignment, cutter and burning settings. These are for new projects, and a change is also applied
  to the open project. Until you change one, new projects copy the open project's settings.
- **Online Lookup**: biography sources and keys.

Alignment offsets belong to your printer or cutter, so new projects always get the last ones you set.

## Folder analysis

Point it at an album folder and it fills everything in:

- **Tracks** from tags (MP3, FLAC, M4A/AAC, Ogg, Opus, WAV, AIFF, WMA, APE, WavPack) or file names
  (`03 - Title.wav`, `03 Artist - Title.mp3`); per-track artist is kept only when it differs
  from the album artist (compilations).
- **Single-file rips with a `.cue` sheet** (`image.wav` + `image.cue`): titles, performers,
  songwriters and track lengths come from the cue.
- **Multi-disc** albums from disc-number tags or `CD1/`, `Disc 2 - Subtitle/` sub-folders.
- **Artwork**: image files classified by name (`cover`/`front`/`folder` → front,
  `back`/`tray`/`inlay` → back, `disc`/`cd` → disc label, `booklet`/`inside` → inside).
  Falls back to art embedded in the audio files.
- **Credits**: composer, lyricist, arranger, conductor, producer, engineer, mixer, mastering,
  performer tags (incl. ID3 TIPL/TMCL). A credit shared by every track becomes one album line;
  one shared by most becomes "Written by X, except where noted" with the exceptions per track.
  Text from `credits*.txt` is added; `notes*.txt`, `liner*.txt`, `info.txt` become liner notes.
- Album title/artist/year fall back to the folder name (`Artist - Album (Year)`).
- MusicBrainz ids written by Picard and other taggers are kept, so an online lookup
  finds exactly the right release and recordings.
- Warnings: disc longer than 74/80 minutes, more than 99 tracks, all-lossy sources.

Track titles in any script print correctly: DejaVu/Liberation/Noto are used when installed, with
automatic fallback to a CJK font (Droid Sans Fallback, MS Gothic …) for characters they lack.
Besides the generic Sans, Serif and Mono, every TrueType font family installed on the system
(as `fc-list` finds it) can be chosen, for the album or for one element; type in the open font
list to search it. PDFs can only embed TrueType outlines, so CFF-based OpenType fonts are not
offered, and a font that refuses embedding prints in Sans.

## Tray card inside (clear jewel cases)

In a clear jewel case the back of the tray card sits right under the disc and shows through
the tray. Turn on **Print Tray Card Inside** (New Project, or Style → Global → Case) to print art there:
the *Tray Card Inside* image (Album page), else the booklet inside image, else the front
cover, over the whole card; with no art at all, the album's title in the middle. Its parts can
be moved, formatted or hidden like any other. It prints on the back of the tray card's sheet,
mirrored to land behind the tray card when the sheet is turned over left-right (automatically
on a two-sided printer, or by hand). `discdesign render --tray-back` does the same.

## Positioning artwork

Images are cropped to fit where they go. The pencil on an image (Album page; on the Style page for an added
booklet page's picture) opens it to drag into place and zoom (scroll, pinch, the slider, or the arrow, + and −
keys). What is dim is cropped off, and the pink line is where the piece is cut out. An image that is used in
several places has one position for all of them; the list beside the slider shows each.

## Longer booklets

Style → Global → Case → **Booklet Pages** makes a booklet of 4 to 24 pages, four to each folded sheet.
The cover, track list, credits and back stay as they are; the pages between have buttons of their own in the
bar across the top (*Pages 4–5* ...), and on the Style page each takes a picture, a heading and text, such as
lyrics. The sheets print with their pages in the right order for folding: put them together with the cover
outside, fold, and staple along the fold if you like. On thick paper the inner pages stick out a little
at the edge, and a jewel case only holds so much, so use thinner paper for a long one.

On the Cut page one *Material* is set at a time: change it between the booklet's sheets and the tray card's
when they are on different paper.

## Printing: a printer and paper for each job

What prints needs different media, so it goes out as separate print jobs, each with its own
printer and paper (Print page; kept for this computer, except the paper size, which is the project's):

- **Booklet** (or **Front Card**, or **Slim Insert**): thinner paper suits a booklet, above all a long
  one. The slim insert is off by default, and turning it on turns off the standard case pieces (and
  back): a case takes one or the other.
- **Tray Card**: card stock or photo paper. A *single* front card shares its sheet, and so its paper,
  unless *Front Card and Tray Card on One Sheet* is off or their paper sizes differ.
- **Disc labels**: Avery 8692 sheets. *Label Position* prints one label, at 1 (top) or 2 (bottom), so
  a half-used sheet can go through again for the next CD; *Both* prints the same label twice.
  With several discs, they fill the sheets starting from that position.
- **Disc**: printable discs, in the disc tray (120 × 120 mm, media "Disc", high quality).

Only what the project has is offered: the insert pieces that are switched on, and either disc
labels or the disc, by its *Disc Type* (Style → Disc).

*Paper Type* and *Paper Source* list what the chosen printer offers, and are sent with the job. When two
jobs of **Print All** go to the same printer on different paper, it stops for you to change the paper.

Each job's **Print** button sends it straight to its printer through CUPS (no dialog; "Ask
each time" opens the print dialog instead). **Export**, next to **Save**,
saves any of the jobs as a PDF instead.

With a printer that prints both sides (e.g. Canon TS702a) and *Print Both Sides
Automatically* on, booklets go as a two-sided job turned over on the short edge, card
sheets with track-list backs on the long edge, and one-sided sheets as a separate
one-sided job, so nothing lands on the back of something else. Other printers get *Two-Sided
by Hand* (print side 1, reload, print side 2) with its test sheets.

The **Album** page uses the whole window for the album itself: its details, artwork and tracks, with the credits
and notes down the right (below them in a narrow window), and so does the **Burn** page. Every track is one line with its samples beside the title; click them
(or **Show All Samples**) for the full list, one sample per line, and the track's credits. The other pages show a preview of the pieces beside them.

The bar across the top has **Global** and a button for each piece (booklet outside, booklet inside,
tray card, disc ...). *Global* shows every piece at once (click one to go to it), and the **Style** page
then has what they share: text, colours, track lengths, case and saved designs. With a piece chosen, the
Style page has only that piece's own settings. On the **Print** page it has every sheet of every job as it prints (marks
included); on the **Cut** page it shows the insert sheets (only their fronts: a back is cut with its front) with the cut (magenta) and fold
(blue) lines; click a sheet in the Cut list to show it. Front cards, tray cards and slim
inserts share a sheet when they fit: with registration marks a front card and a tray card fit
on one US Letter or A4 sheet. Registration marks are on by default for new albums; projects
saved before keep their setting.

## Moving and formatting any part of the design

Click any text or part of the design in the preview (a title, the track list, the
biography, the QR code, the spine text, the disc's title or accent ring ...) to select it:
its options replace the page on the left (**Return To Design** or Esc goes back):

- **Show**: hidden elements are left out of the print; the preview marks where they
  were with a red dashed box, so they can still be clicked and shown again.
- **Size**, **Font**, **Own Colour**, **Text Effect**, its colour and **Box Corners** (rounded
  or square): each overrides the album's setting (Style → Global → Text) for this element only.
  Text effects: *Outline* and *Box* go round each line; *Frosted box* (the art blurred in a box
  tinted with the effect colour), *Blur behind* (the art blurred, fading out at the edges) and
  *Soft shade* (a soft-edged scrim of the effect colour) cover the whole element at once.
  *Effect Strength* (Style → Global → Text, 50% by default, or per element) sets how strong those three are:
  drag the slider or type a percentage in the box beside it.
- **Effect Margins** (shown when the element has an effect other than *Outline*): how many mm further
  from the text the effect reaches, at the sides and at the top and bottom. 0 is its normal margin,
  below 0 is closer. On curved text, the sides are the ends of the curve.
- **Position**: drag the element, use the arrow keys (0.5 mm; Shift: 5 mm), or type the
  distance in mm. **Reset This Element** puts it back.

**Track lists** are laid out per piece (Style page, *Track List*): number of columns, largest text size,
line spacing, position and track numbers. Text shrinks until every track fits, and in columns you
choose, long titles take a second line. *Track Details* (credits and samples under each track) is on in
the booklet and off on the tray card, which has less room; if they don't all fit there they are shortened.

Curved disc text can be moved in and out with *Distance from Edge* (Style page, with a disc chosen).

**Bar Behind Title** (Style → Booklet outside → Front Cover, off by default) puts a solid bar across the whole front cover
behind the title and artist, instead of the art's fade to dark. *Bar Colour* starts as the
background colour. The disc has a *Bar Behind Text* of its own (Style → Disc), black to start
with: across the disc for straight text (*Curved Text* off), which sits near the top, or a ring
behind curved text, in a top and a bottom part that each go 0 to 180 degrees round (both at 180:
a full circle). *Bar Width* sets how wide it is, and *End Radius* rounds
the ends of the ring's parts (0: square; half the bar width: fully round). The bar is an element too: click it to raise it, resize its height or hide it.

Scroll over the preview to zoom in (up to 8×, around the mouse; the preview re-renders
sharper as you go). Drag empty space, or drag with the middle button, to pan; Ctrl+0, a
double-click on empty space or the zoom button in the preview's corner shows the whole piece
again.

Each element is separate per piece: the booklet's track list and the tray card's are
changed independently. Changes are saved with the project.

**Designs** (Style → Global): *Save Design As…* stores the whole look (colours, font, the
Style settings and every element change) under a name; *Apply* uses a saved design on
the open album; *New Albums Start With* picks one for every new project;
*Reset* clears the element changes, and *Reset Design to Default* everything. Designs
are kept in `$XDG_CONFIG_HOME/discdesign/designs/` (Flatpak:
`~/.var/app/io.github.MooseOnTehLoose.discdesign/config/discdesign/designs/`).

## Online lookup: credits, samples and an artist biography

*Look Up Online* (Album page) or `discdesign lookup` adds what the files don't say:

- **Credits** from [MusicBrainz](https://musicbrainz.org): writers and lyricists of each
  song, producers, engineers, mixing and mastering, and who played what. A credit role the
  tags (or you) already give is left alone, so running it twice changes nothing.
- **Samples** from MusicBrainz: *Samples “Juicy Fruit” by Mtume (1983)*, printed under the
  track with its credits, and editable per track.
- **About the artist**: a biography from the sources switched on in *Preferences* (main menu,
  Ctrl+,), tried in this order: **Wikipedia** (free), **Last.fm** (API key; new keys need Last.fm
  Pro, so it is off by default), **Discogs** (free personal access token, from Discogs → Settings
  → Developers) and **Libre.fm** (free, no key; short texts). The first one found is used; when it
  is only a line or two, the next sources' text is added. The artist is always matched through
  their MusicBrainz entry (its Wikipedia, Wikidata, Last.fm and Discogs links, or the MusicBrainz
  id Wikidata and Libre.fm record), never by name alone, so a namesake's text is never used. It
  prints on the booklet's outside back with a source line (Wikipedia and Last.fm text is
  CC BY-SA, which requires it): keep it if you share the booklet. Keys and tokens are entered in
  Preferences, each with a *Check* button, and kept in `~/.config/discdesign/settings.json`
  (inside the Flatpak, `~/.var/app/io.github.MooseOnTehLoose.discdesign/config/discdesign/`),
  readable only by you.
- **WhoSampled**, the most complete sample database, has no public API and blocks scripts,
  so *Find Samples* (Album page) opens the album's page there in your browser
  together with a paste window: on the page press Ctrl+A, Ctrl+C, then Ctrl+V (or *Paste*) in
  the window. It reads the HTML the browser puts on the clipboard, so the page's links come too:
  each track is matched by its title or its WhoSampled address (ignoring case and punctuation),
  each sample keeps its WhoSampled page (so pasting again never adds it twice), and a page for a
  different artist is flagged. "Was sampled in" lists are ignored. *Add Samples* fills the
  tracks' Samples fields and sets *Samples Page* (Album page) to the album's WhoSampled page,
  which prints as a **QR code** on the booklet's outside back (Style → Booklet outside → Contents → Samples QR Code; clear
  the address for none). A second QR code, **Bandcamp**, goes beside it when Album →
  *Bandcamp Page* has an address (Style → Booklet outside → Contents → Bandcamp QR Code); *Look Up Online* fills that in
  from MusicBrainz: the album's Bandcamp page, else the artist's. Plain text without links works too, minus the links and the QR code. The search button on each track searches WhoSampled for that track;
  type what it lists into the track's Samples field. Without the GUI:
  `discdesign samples album.json copied-page.txt`; to keep the links, save the clipboard's HTML
  (`wl-paste -t text/html > page.html`, or `xclip -o -selection clipboard -t text/html` on X11). For independent beat tapes it is often the only source: for
  Flamingosis's *Mood Provider* it lists 14 samples where MusicBrainz and Genius have none.

The album is matched as a whole release first (by the tagged MusicBrainz id, else by
title, artist and track list); tracks that don't match, such as those on a mixtape, are
looked up one by one by title, artist and length. Coverage is best for well-known
releases. Community data has gaps and the odd mistake, so read it over before printing.
Answers are cached for 30 days in `~/.cache/discdesign/lookup`. MusicBrainz is asked at
most once a second, so a sample-heavy album can take a minute or two. Set
`DISCDESIGN_MUSICBRAINZ=https://beta.musicbrainz.org/ws/2/` to use another server, and
`discdesign lookup --bio-sources discogs,librefm` to choose biography sources for one run.

## Running

```bash
./discdesign.sh                               # GUI (creates .venv on first run)
./discdesign.sh gui ~/Music/Some\ Album        # GUI, analyze this folder
./discdesign.sh analyze ~/Music/Album -o album.json   # scan + save an editable project
./discdesign.sh render album.json -o album.pdf        # or render a folder directly
./discdesign.sh lookup album.json                     # add credits, samples, bio (updates the file)
./discdesign.sh render ~/Music/Album -o out.pdf --pieces disc_labels --label-offset 0.5 -1
./discdesign.sh render ~/Music/A ~/Music/B -o two.pdf --single-back   # two albums, shared sheets
./discdesign.sh calibrate -o avery-test.pdf    # Avery 8692 alignment sheet
./discdesign.sh duplex-test -o duplex.pdf      # learn manual two-sided printing (booklet)
./discdesign.sh duplex-test --cards -o duplex-cards.pdf   # ...and for the single-card sheet
./discdesign.sh disc ~/Music/Album -o disc.pdf --print Canon_TS700_series  # print onto a printable CD
./discdesign.sh disc --test --print Canon_TS700_series                      # disc tray alignment test
./discdesign.sh disc-align album.json --scan --save   # measure that test on a flatbed, store the offsets
```

`render` options: `--pieces standard_front standard_tray disc_labels` (or `slim`), `--paper letter|a4`,
`--tray-paper letter|a4` (the tray card's own), `--booklet-pages N`,
`--single-front`, `--single-back` (track list on the card's back), `--no-crop-marks`,
`--rotate-inside`, `--rotate-card-backs`, `--label-offset X Y`, `--label-position 1|2|both`, `--outlines`. With two sources,
the first album's saved print settings apply to both.

`disc` options: `--disc-type cmc-watershield|verbatim-matte` (a disc template: sets the next
three), `--outer MM` (printable diameter, default 117.5), `--inner MM` (unprinted hub, default 24
for hub-printable discs; about 41 for others), `--offset X Y` (tray alignment, + = right/down),
`--copies N`, `--media matte|glossy`, `--tone PCT` (tone correction, default 100; 0 = off), `--lp-option NAME=VALUE`, `--test`.

The GUI (GTK 4 + libadwaita) has pages for the album (info, credits, notes, artwork, and
tracks: edit, reorder, add discs), style (themes, colours, fonts, darkening of art behind text) and print
settings, with a live preview of every piece. Projects save as JSON. Folders and images are
chosen with the desktop's file chooser, so network locations from Files (SMB, SFTP, NFS,
WebDAV) work. You can also drag an album folder onto the window, or an image onto an
artwork tile.

Requires Python 3.10+, `reportlab`, `mutagen`, `Pillow`, `pypdfium2` (preview), and for the GUI
GTK 4.10+, libadwaita 1.7+ and PyGObject. Those come from your distribution (e.g.
`python3-gi gir1.2-gtk-4.0 gir1.2-adw-1`); create the virtualenv with
`--system-site-packages` so it can see them, as `discdesign.sh` does.

### Printing on discs (Canon TS702a and other disc-tray PIXMAs)

No Canon software is needed. The printer's driverless (IPP Everywhere / AirPrint) queue
advertises a disc tray: media source and type `disc` on a 120 × 120 mm page with 0.1 mm margins.
discdesign renders each disc's label art clipped to the printable ring, centred on that page
(nothing is printed past the printable diameter: ink outside the disc lands on the tray), and
sends it with `PageSize=120x120mm InputSlot=Disc MediaType=Disc cupsPrintQuality=High`
(at Normal quality the TS702a prints discs much lighter and flatter).

Even at High quality a matte disc prints lighter and flatter than paper: the coating's darkest
black is only about 27% of the way down from white, and midtones drift toward it. *Tone Correction*
(Print page, or `--tone`) pre-compensates using the TS702a's response measured on Verbatim matte
discs (per colour channel, `DISC_RESPONSES` in `render.py`). Glossy discs go the other way: on a CMC
WaterShield the midtones print about 10-15% darker than the design, so the glossy correction
lightens them. *Disc Surface* (or `--media`) picks which correction is used and is Glossy by
default; set it to Matte for Verbatim-style matte discs. `--tone 0` sends the design unchanged.

*Disc* (Print page, or `--disc-type`) picks a template for a known disc, setting the printable
and hub diameters and the surface together; changing any of them by hand shows Custom. Each was
measured from a 600 dpi scan of a blank disc, keeping about 0.25 mm clear of the coating's edges:

| Template | Disc | White coating | Printed area | Surface |
|---|---|---|---|---|
| CMC Pro WaterShield CD-R (TCDR-WPP-SB-WS1), the default | 119.7 mm | to ≈118.0 mm, hub-printable down to ≈23.5 mm | 117.5 / 24 mm | glossy |
| Verbatim 95252 white matte inkjet | 119.9 mm | to 118.5 mm, hub not printable | 118 / 41 mm | matte |
 Values above the midtones are aimed at exactly, and
the shadows ease down to the coating's limit so they keep their detail. With correction on, each
disc page goes to the printer as a 600 dpi image, clipped to the printable ring. The preview shows
how the disc will look at the chosen correction: the design itself at 100%, darker (glossy) or
lighter (matte) below that.

1. Send the job (GUI: *Print → Disc → Print*, or `discdesign disc … --print`).
2. Wait for the printer to ask for the disc. Then take the multi-purpose tray from the back
   of the cassette, put the disc on it print side up, and slide it in up to the arrows.
   Don't insert the tray before the printer asks, or it is ejected. If you wait too long,
   the printer times out and needs OK pressed.
3. Each disc in the job asks for the next one in turn.

To align: print the alignment test on a spare disc, lay it face down on a flatbed scanner (clear of
the glass's edges, lid closed) and use *Measure Offsets from Scan…* on the Print page, or
`discdesign disc-align PROJECT.json --scan --save`. It scans the disc at 600 dpi, fits the printed
ring and the disc's edge, finds which way is up from the dot on the test, and offers corrected
offsets. Any SANE scanner works; network ones need `sane-airscan`. With another scanner (or in
the Flatpak, which has no `scanimage`), scan at 600 dpi yourself and use *Measure Offsets from Scan
Image…* or `disc-align --image FILE`. The tray seats discs about 0.2 mm differently each time, so
one round is usually enough.

By hand: the white gaps between the printed outer ring and the disc's edge should be equal all
round. If the left gap is wider than the right, the print sits too far right: set *Disc Offset X*
to (right gap − left gap) ÷ 2, a negative number. Likewise for Y with the bottom and top gaps:
(bottom − top) ÷ 2, where TOP is printed (+ moves the print down, away from TOP).

Even at High quality a matte disc prints lighter and flatter than paper: the coating's darkest
black is only about 27% of the way down from white, and midtones drift toward it. *Tone Correction*
(Print page, or `--tone`) pre-compensates using the TS702a's response measured on Verbatim matte
discs (per colour channel, `DISC_RESPONSES` in `render.py`). Glossy discs go the other way: on a CMC
WaterShield the midtones print about 10-15% darker than the design, so the glossy correction
lightens them. *Disc Surface* (or `--media`) picks which correction is used and is Glossy by
default; set it to Matte for Verbatim-style matte discs. `--tone 0` sends the design unchanged. Values above the midtones are aimed at exactly, and
the shadows ease down to the coating's limit so they keep their detail. With correction on, each
disc page goes to the printer as a 600 dpi image, clipped to the printable ring. The preview shows
how the disc will look at the chosen correction: the design itself at 100%, darker (glossy) or
lighter (matte) below that.

1. Send the job (GUI: *Print → Disc → Print*, or `discdesign disc … --print`).
2. Wait for the printer to ask for the disc. Then take the multi-purpose tray from the back
   of the cassette, put the disc on it print side up, and slide it in up to the arrows.
   Don't insert the tray before the printer asks, or it is ejected. If you wait too long,
   the printer times out and needs OK pressed.
3. Each disc in the job asks for the next one in turn.

To align: print the alignment test on a spare disc. The white gaps between the printed outer
ring and the disc's edge should be equal all round. If the left gap is wider than the right,
the print sits too far right: set *Disc Offset X* to (right gap − left gap) ÷ 2, a negative
number. Likewise for Y with the bottom and top gaps: (bottom − top) ÷ 2, where TOP is printed
(+ moves the print down, away from TOP).

### Flatpak

```bash
flatpak install --user flathub org.gnome.Sdk//51 org.gnome.Platform//51 org.flatpak.Builder
./flatpak/build.sh            # build + install for this user
./flatpak/build.sh bundle     # also write dist/: the bundle (one installable file) + GPL sources
./flatpak/build.sh release    # bundle, then publish dist/ as GitHub release v<version>
flatpak run io.github.MooseOnTehLoose.discdesign                  # GUI
flatpak run io.github.MooseOnTehLoose.discdesign render ~/Music/Album -o ~/album.pdf
```

The GNOME runtime provides Python, GTK 4, libadwaita and PyGObject; the manifest only adds
the Python packages. Those are x86_64 wheels built for Python 3.14 (Pillow and
charset-normalizer are version-specific), so when the runtime moves to a new Python minor
version, update their URLs. Network shares are reached through the file chooser portal. The
sandbox also keeps access to your home folder and removable drives (`/run/media`, `/media`),
so saved projects can find their artwork again. Your system fonts are used through
`/run/host/fonts`.

## Printing directly

Each job has a **Print** button on the Print page. Ctrl+P prints what the preview is showing: the piece
chosen on the Style page (alone on its sheet), or the job whose sheet is shown on the Print and Cut pages.
**Print All** (Ctrl+Shift+P) lists what the project has, and each job goes to its own printer after the
one before it was sent. **Export**, to the right of **Save**, saves a job as a PDF; Ctrl+E exports what the
preview is showing.

Printers are chosen on the Print page or in Preferences; without one, the system print dialog
opens. The pages go to CUPS as they are, with scaling turned off (`print-scaling=none`), so they
print at actual size. If a printer can't print both sides, Disc Design stops for you to turn the
sheet over.

From the command line, `render --print [PRINTER]` sends the pages straight to CUPS, with or
without `-o` to keep the PDF as well. On a printer that can't print both sides, it stops before
the back of each sheet, as described under the G620 below:

```bash
discdesign render ~/Music/Album --print Canon_G620 --lp-option MediaType=Com.canon.mtglossy
```

The Flatpak prints through the desktop's print portal: the system print dialog comes from the
desktop, and the app hands it the finished PDF. `render --print` talks to CUPS directly, so it
works in the Flatpak too.

## Burning an audio CD

The **Burn** page writes an imported album to a CD-R that plays in any CD player. It works for
albums opened from a folder, or projects saved from one, since it needs the audio files.

- The files (FLAC, MP3, Ogg, Opus, ALAC, AAC, WAV) are decoded with GStreamer to CD audio:
  44.1 kHz, 16-bit. 16-bit files come through bit for bit; 24-bit and hi-res files are dithered.
- The tracks are joined into one image and written disc-at-once by **cdrdao**: no pause between
  tracks, as in the files (gapless), or a 2-second pause. An album ripped as one file with a cue
  sheet is split where the cue sheet says.
- **CD-TEXT** carries the album and track titles, for players and car stereos that show them.
  CD-TEXT is plain ASCII, so accented letters lose their accents.
- **Simulate Only** runs the whole burn with the laser off. Afterwards the drive treats the disc
  as written until it's taken out and put back.
- Up to 79:57 fits on an 80-minute CD-R, and 99 tracks. Multi-disc albums are burned one disc at
  a time.

Needs `cdrdao` (`sudo apt install cdrdao`) and write access to the drive (the `cdrom` group, or
the desktop's own device access). The Flatpak includes cdrdao 1.2.6 and has access to the drive
(`--device=all`). From the command line:

```bash
discdesign burn ~/Music/Album --list          # tracks, drive and disc
discdesign burn ~/Music/Album --simulate      # laser off
discdesign burn ~/Music/Album --speed 16      # burn; --gap 2 for pauses, --disc 2 for disc 2
```

## Printing on the Canon PIXMA G620

- Print at **100% / Actual size**. Turn off "fit to page" and borderless printing. Borderless
  enlarges the page and will throw the disc labels off.
- **Two-sided sheets wait for you:** the G620 can't print both sides, so when a job goes to it
  from the Print page (or `render --print`), the back of each sheet is sent *held*: it waits in
  the print queue while the front prints. Disc Design then asks you to turn the sheet over and
  put it back in the tray, and **Print the Back** releases it. **Cancel the Rest** deletes the
  held jobs. Anything after the first back waits too, so nothing prints while the sheet is out.
  Held jobs also show in the system's printer settings, where they can be released or cancelled.
- **Booklet (2-sided):**
  1. Print the duplex test on plain paper: **Booklet Duplex Test…** on the Print page (or
     `duplex-test --print Canon_G620`). It prints side 1, waits while you put the sheet back,
     then prints side 2.
  2. Hold it to the light. The frames should line up, and SIDE 2 should be upright when you turn
     the sheet like a book page. If it is upside down, tick **Rotate booklet inside 180°**
     (`--rotate-inside`). Make a note of how you reloaded the paper.
  3. For real prints, reload the same way when Disc Design asks.
- **Single cards with the track list on the back:** the card sheet is portrait and turns over
  left-right, unlike the landscape booklet, so it has its own test (`duplex-test --cards`) and
  its own setting, **Rotate card backs 180°** (`--rotate-card-backs`). Print the front-card page,
  reload, then print the card-back page. The cards are centred, so each back lands behind its
  own front. Cut the two cards apart along the shared crop lines.
- **Avery 8692:** print `calibrate` on plain paper, lay it over a label sheet against a window
  and measure the offset (tick marks are 1 mm apart). Enter it as Offset X/Y. Feed label sheets
  one at a time. For the media type, try *Matte Photo Paper* first; if the ink smears, use
  *Plain paper*.
- Use card stock (around 65–80 lb cover / 170–220 gsm) for inserts. Choose a matching media
  type so the printer uses the right amount of ink.

## Cutting on a Silhouette Cameo (print & cut)

Disc Design can drive a Silhouette Cameo (tested target: Cameo 5) over Bluetooth LE. It cuts the
printed inserts out on their trim lines and creases the fold lines (booklet spine, tray-card
spines, slim-insert fold). No Silhouette Studio is needed. Disc labels are skipped because
Avery 8692 sheets are already die-cut.

1. **Registration Marks** are on by default (Print or Cut page). Export and print the PDF. The
   pages to cut get Silhouette type-1 marks (5 mm square at the top-left, 10 mm × 0.5 mm L marks,
   10 mm from the edges) and have no crop marks.
2. Press **Find** to connect to the cutter. Then print the **Test Sheet** and cut it (see below).
   A 10 mm square with a triangle inside is cut 10 mm from the mat's top-left corner. The
   settings start at the tested glossy photo paper preset: ES mat, force 25, speed 5, AutoBlade
   depth 8.
3. Put a printed page face up on a 12×12 in mat, black square at the top-left. Load it with the
   arrow button and press **Cut** next to that page. The Cameo goes home, finds the marks, creases
   the fold lines, cuts, then unloads the mat on its own.

**Cutting Mat**: pick the mat you use. The adhesive and the electrostatic (ES) mats hold the paper
in different places, and the Cameo has to be told which one is loaded. On the ES mat, lay the
plastic protective sheet the right way round (it isn't square), put the paper on top, load it
and press the ES button.

**Material** fills in mat, force, speed, depth and passes:

| Material | Mat | Force | Speed | Depth | Notes |
|---|---|---|---|---|---|
| Glossy photo paper, ES mat | ES | 25 | 5 | 8 | tested on 0.22 mm glossy with a new AutoBlade: clean, no slip; also scores fold lines (depth 1, force 15) |

For other paper choose **Custom**, start from the glossy settings and adjust with the test sheet.

A worn blade cuts much shallower than its depth setting suggests: if the cut stops short, try a
new AutoBlade before raising the numbers. For a manual (ratchet) blade, set AutoBlade Depth to 0
and set the depth on the blade.

Fold lines can be creased with the **embossing tool** (tool holder 2 by default, with the blade in
holder 1), a **light blade score** (holder 1, depth 1), a **perforation**, or not at all. The embossing
tool needs Silhouette's embossing mat, which Disc Design doesn't support yet: on cutting mats it drags
the mat until it skips or locks up (heavy glossy photo paper: the electrostatic mat lost its grip at
force 23 and stalled at 30; a light grip adhesive mat skipped from 21 and locked up at 25). So Disc
Design won't use the embossing tool for now and switches fold lines to the blade score.

**Test Sheet** (Cut page): *Print…* prints a sheet with registration marks, a test cut (a square
with a triangle inside) and a strip with fold lines at forces 10, 15, 20, 25 and 30, each printed
beside its line. Put it on the mat like any print & cut sheet and press *Cut…*: the Cameo finds the
marks, creases the lines with the current fold setting (the embossing tool by default) and cuts the
square, the triangle and the strip out. The triangle should lift out cleanly; fold the strip along
each line and use the lowest force that folds cleanly without cracking the surface.

Every job Disc Design sends finds the registration marks on the paper before anything touches it:
a job that would cut or crease without them is refused, so nothing lands off the paper and on the mat.

Command line equivalents:

```bash
./discdesign.sh render ~/Music/A -o a.pdf --cut-marks       # export with registration marks
./discdesign.sh cutter                                      # find the Cameo, show version/status
./discdesign.sh cut ~/Music/A --list                        # pages that can be cut
./discdesign.sh cut ~/Music/A --page 1                      # cut page 1
./discdesign.sh cut ~/Music/A --page 1 --material glossy-photo-es
./discdesign.sh cut ~/Music/A --page 1 --mat es --force 30 --depth 8
./discdesign.sh cut ~/Music/A --page 1 --dry-run cmds.txt   # just write the commands
./discdesign.sh cut ~/Music/A --test-sheet-pdf test.pdf    # print this test sheet, then:
./discdesign.sh cut ~/Music/A --test-sheet                  # or pick the forces: --test-sheet 15 20 25
```

Give `cut` the same sources and options you exported with, so its page numbers match the PDF.

Material presets (`--material`, or Material on the Cut page): `plain-paper-es`, `photo-light-es`
(light 30 lb photo paper for folding booklets), `glossy-photo-es`, `satin-photo-es`,
`matte-photo-es`, `cardstock-es`. All are for the electrostatic mat. Only `glossy-photo-es` is
tested on a Cameo 5; the others are starting points, so cut the test sheet first.
Protocol notes and test results are in [docs/cameo5-findings.md](docs/cameo5-findings.md).
Bluetooth uses the `bleak` package (the Flatpak includes it and has BlueZ access). Keep the Cameo
in range, and close Silhouette Studio or Silhouette Go on other devices: a connected Cameo
stops advertising.

## Geometry notes

- The Avery 8692 disc positions are the common 2-up layout: centres 4.25" from the left edge and
  2.84" / 8.16" from the top, 4.65" face, about 1.61" hub hole. Avery doesn't publish exact
  coordinates, so check them with the calibration sheet. The 8692's small spine labels are
  not supported.
- Insert dimensions are the usual print specs. Cases vary slightly, so cut on the crop marks
  and try the fit before printing a batch.

## License

Disc Design is MIT licensed: see [LICENSE](LICENSE).

The Flatpak also bundles two GPL components: **cdrdao** (GPL-2.0), which writes the CD, and
**mutagen** (GPL-2.0-or-later), which reads the audio tags. Each
[release](https://github.com/MooseOnTehLoose/discdesign/releases) that has a Flatpak bundle
also has their source attached: the exact files the bundle was built from, as pinned by
checksum in the [Flatpak manifest](flatpak/io.github.MooseOnTehLoose.discdesign.yml). If you
pass the Flatpak on, pass on that source with it, or say where to get it. The license texts
are inside the Flatpak, under `share/licenses` and in the Python packages' `dist-info` folders.
