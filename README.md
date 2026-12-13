# discdesign

Design and print everything for a burned audio CD:

| Piece | Size | Notes |
|---|---|---|
| Standard jewel case front: **folded booklet** | 240 × 120 mm, 2 sides | outside: back + front cover; inside: track list + credits/notes |
| Standard jewel case front: **single card** | 120 × 120 mm, 1 or 2 sides | instead of the booklet; optional track list on the back (seen inside the lid when the case is open) |
| Standard jewel case **tray card** | 151 × 118 mm | 138 mm back + two 6.5 mm spines with text |
| **Slim** jewel case insert | 240 × 120 mm | back panel (shows through the tray) + front, fold in half |
| **Avery 8692** disc labels | 4.65" discs, 2 per US Letter sheet | print-to-the-edge, curved or straight text, optional track list |
| **Printable discs** (Canon disc tray, e.g. TS702a) | 120 × 120 mm page per disc | the disc-label design printed straight onto inkjet-printable CDs |

All print-ready PDF output, with 3 mm bleed, crop marks and fold marks.

**Two albums at once.** Load a second album (the *Album 1 | Album 2* switch in the GUI, or a
second source on the command line) and they print together: both single front cards (and
their backs) share one Letter/A4 sheet, and both disc labels share one Avery 8692 sheet.
Booklets, tray cards and slim inserts are laid out one after another in the same PDF. Both
albums use the same print settings.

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
- Warnings: disc longer than 74/80 minutes, more than 99 tracks, all-lossy sources.

Track titles in any script print correctly: DejaVu/Liberation/Noto are used when installed, with
automatic fallback to a CJK font (Droid Sans Fallback, MS Gothic …) for characters they lack.

## Running

```bash
./discdesign.sh                               # GUI (creates .venv on first run)
./discdesign.sh gui ~/Music/Some\ Album        # GUI, analyze this folder
./discdesign.sh analyze ~/Music/Album -o album.json   # scan + save an editable project
./discdesign.sh render album.json -o album.pdf        # or render a folder directly
./discdesign.sh render ~/Music/Album -o out.pdf --pieces disc_labels --label-offset 0.5 -1
./discdesign.sh render ~/Music/A ~/Music/B -o two.pdf --single-back   # two albums, shared sheets
./discdesign.sh calibrate -o avery-test.pdf    # Avery 8692 alignment sheet
./discdesign.sh duplex-test -o duplex.pdf      # learn manual two-sided printing (booklet)
./discdesign.sh duplex-test --cards -o duplex-cards.pdf   # ...and for the single-card sheet
./discdesign.sh disc ~/Music/Album -o disc.pdf --print Canon_TS700_series  # print onto a printable CD
./discdesign.sh disc --test --print Canon_TS700_series                      # disc tray alignment test
./discdesign.sh disc-align album.json --scan --save   # measure that test on a flatbed, store the offsets
```

`render` options: `--pieces standard_front standard_tray slim disc_labels`, `--paper letter|a4`,
`--single-front`, `--single-back` (track list on the card's back), `--no-crop-marks`,
`--rotate-inside`, `--rotate-card-backs`, `--label-offset X Y`, `--outlines`. With two sources,
the first album's saved print settings apply to both.

`disc` options: `--outer MM` (printable diameter, default 118), `--inner MM` (unprinted hub,
default 41; about 22 for hub-printable discs), `--offset X Y` (tray alignment, + = right/down),
`--copies N`, `--tone PCT` (tone correction, default 100; 0 = off), `--lp-option NAME=VALUE`, `--test`.

The GUI (GTK 4 + libadwaita) has pages for album info/credits/notes, tracks (edit, reorder,
add discs), artwork, style (themes, colours, fonts, darkening of art behind text) and print
settings, with a live preview of every piece. Projects save as JSON. Folders and images are
chosen with the desktop's file chooser, so network locations from Files (SMB, SFTP, NFS,
WebDAV) work. You can also drag an album folder onto the window, or an image onto an
artwork row.

Requires Python 3.10+, `reportlab`, `mutagen`, `Pillow`, `pypdfium2` (preview), and for the GUI
GTK 4.10+, libadwaita 1.6+ and PyGObject. Those come from your distribution (e.g.
`python3-gi gir1.2-gtk-4.0 gir1.2-adw-1`); create the virtualenv with
`--system-site-packages` so it can see them, as `discdesign.sh` does.

### Printing on discs (Canon TS702a and other disc-tray PIXMAs)

No Canon software is needed. The printer's driverless (IPP Everywhere / AirPrint) queue
advertises a disc tray: media source and type `disc` on a 120 × 120 mm page with 0.1 mm margins.
discdesign renders each disc's label art clipped to the printable ring, centred on that page
(nothing is printed past the printable diameter: ink outside the disc lands on the tray), and
sends it with `PageSize=120x120mm InputSlot=Disc MediaType=Disc cupsPrintQuality=High`
(at Normal quality the TS702a prints discs much lighter and flatter).

Even at High quality a disc prints lighter and flatter than paper: the coating's darkest black
is only about 27% of the way down from white, and midtones drift toward it. *Tone Correction*
(Print page, or `--tone`) pre-compensates using the TS702a's measured response (per colour
channel, `DISC_RESPONSE` in `render.py`). Values above the midtones are aimed at exactly, and
the shadows ease down to the coating's limit so they keep their detail. With correction on, each
disc page goes to the printer as a 600 dpi image, clipped to the printable ring. The preview shows
the design itself, not the pre-compensated image.

1. Send the job (GUI: *Print → Printable Discs → Print on Disc…*, or `discdesign disc … --print`).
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

Even at High quality a disc prints lighter and flatter than paper: the coating's darkest black
is only about 27% of the way down from white, and midtones drift toward it. *Tone Correction*
(Print page, or `--tone`) pre-compensates using the TS702a's measured response (per colour
channel, `DISC_RESPONSE` in `render.py`). Values above the midtones are aimed at exactly, and
the shadows ease down to the coating's limit so they keep their detail. With correction on, each
disc page goes to the printer as a 600 dpi image, clipped to the printable ring. The preview shows
the design itself, not the pre-compensated image.

1. Send the job (GUI: *Print → Printable Discs → Print on Disc…*, or `discdesign disc … --print`).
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

The printer button next to **Export PDF** (Ctrl+P; Ctrl+Shift+P for only the current album, and
the Export menu has both) opens the system print dialog and sends the same pages that Export PDF
writes. The pages go to CUPS as they are, with scaling turned off (`print-scaling=none`), so they
print at actual size. Pick the paper type (e.g. glossy photo paper) in the dialog's printer
options. For the two-sided booklet and cards, print the pages one at a time with the dialog's
page range.

From the command line, `render --print [PRINTER]` does the same through `lp`, with or without
`-o` to keep the PDF as well:

```bash
discdesign render ~/Music/Album --print Canon_G620 --lp-option MediaType=Com.canon.mtglossy
```

The Flatpak prints through the desktop's print portal: the system print dialog comes from the
desktop, and the app hands it the finished PDF. `render --print` needs `lp`, so use it outside
the Flatpak.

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
- **Booklet (2-sided):** the G620 has no automatic duplexer, so print it manually:
  1. Print `duplex-test` on plain paper. Print page 1, put the sheet back in, print page 2.
  2. Hold it to the light. The frames should line up, and SIDE 2 should be upright when you turn
     the sheet like a book page. If it is upside down, tick **Rotate booklet inside 180°**
     (`--rotate-inside`). Make a note of how you reloaded the paper.
  3. For real prints, print only the OUTSIDE page, reload the same way, then print only the
     INSIDE page.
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

1. On the **Cut** page, turn on **Registration Marks**. Then export and print the PDF. The
   pages to cut get Silhouette type-1 marks (5 mm square at the top-left, 10 mm × 0.5 mm L marks,
   10 mm from the edges) and have no crop marks.
2. Press **Find** to connect to the cutter, then run a **Test Cut** on a scrap of your card stock.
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

For other paper choose **Custom**, start from the glossy settings and adjust with test cuts.

A worn blade cuts much shallower than its depth setting suggests: if the cut stops short, try a
new AutoBlade before raising the numbers. For a manual (ratchet) blade, set AutoBlade Depth to 0
and set the depth on the blade.

Fold lines can be creased with the **embossing tool** (tool holder 2 by default, with the blade in
holder 1), a **light blade score** (holder 1, depth 1), a **perforation**, or not at all.

Command line equivalents:

```bash
./discdesign.sh render ~/Music/A -o a.pdf --cut-marks       # export with registration marks
./discdesign.sh cutter                                      # find the Cameo, show version/status
./discdesign.sh cut ~/Music/A --list                        # pages that can be cut
./discdesign.sh cut ~/Music/A --page 1                      # cut page 1
./discdesign.sh cut ~/Music/A --page 1 --material glossy-photo-es
./discdesign.sh cut ~/Music/A --page 1 --mat es --force 30 --depth 8
./discdesign.sh cut ~/Music/A --page 1 --dry-run cmds.txt   # just write the commands
./discdesign.sh cut ~/Music/A --test-cut
```

Give `cut` the same sources and options you exported with, so its page numbers match the PDF.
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
