# gpx2anim

Animate a GPX hike as a **GIF or MP4**: the track draws itself over the IGN contour map while
the elevation profile fills up. Three formats: 16:9 (1920 × 1080), square (1080 × 1080) and
vertical (1080 × 1920) for stories and reels.

![landscape, satellite theme](examples/ayguelongue_landscape.gif)

| `--format square --theme wood` | `--format portrait --theme midnight` |
|---|---|
| ![square](examples/ayguelongue_square_wood.png) | ![portrait](examples/ayguelongue_portrait_midnight.png) |

gpx2anim is one of three tools sharing the same engine ([gpx2core](https://github.com/YannickRiou/gpx2core),
included here as a git submodule):

- [gpx2engraving](https://github.com/YannickRiou/gpx2engraving) — the plate as a laser-ready SVG.
- [gpx2map](https://github.com/YannickRiou/gpx2map) — the plate as a themed picture.
- **gpx2anim** — the plate animated.

## Requirements

- **Windows with QGIS** (3.28 or newer): the script runs with the Python bundled with QGIS,
  which has numpy, scipy, shapely, pyproj, contourpy, fontTools, matplotlib and Pillow.
  `gpx2anim.bat` finds it. Any Python 3.10+ with those packages works too.
- **MP4 output needs ffmpeg**: on the `PATH`, given with `--ffmpeg`, in the `FFMPEG` variable,
  or installed with `pip install imageio-ffmpeg`. **GIF output needs nothing else.**
- Internet access for the IGN elevation model and, with the `satellite` theme, the orthophoto.
  Both are cached in `cache/`. Coverage: France.

```bash
git clone --recursive https://github.com/YannickRiou/gpx2anim.git
```

Already cloned without `--recursive`? Run `git submodule update --init` to fetch `core/`.

## Usage

```bat
gpx2anim.bat hike.gpx -t "Pic de Cagire" --lang fr --summit -o cagire.mp4
gpx2anim.bat hike.gpx -t "Pic de Cagire" --format portrait --theme satellite -o cagire_story.mp4
gpx2anim.bat day1.gpx day2.gpx -t "Col de Joclar" --format square --theme midnight --fps 15 -o joclar.gif
gpx2anim.bat hike.gpx -t "Pic de Cagire" --speed 1.5 --theme noir --track-color #DBE64C -o cagire.mp4
gpx2anim.bat hike.gpx -t "Pic de Cagire" --still 6 -o cagire.mp4       :: one PNG frame at 6 s, to check
```

Several GPX files are merged into one trip, exactly as in gpx2engraving. The content options
are the same as gpx2engraving and gpx2map: `--title`, `--summit`, `--lang`, `--track-smooth`,
`--despike`, `--distance`, `--ascent`, `--date`, `--show-duration`, `--interval`,
`--track-width`, `--water osm`... see `gpx2anim.bat --help`. Keep the title and `--lang` in the
same language.

### Video

| Option | Default | Effect |
|---|---|---|
| `--format`, `-f` | `landscape` | `landscape` 1920×1080, `square` 1080×1080, `portrait` 1080×1920 |
| `--video-size WxH` | | custom size in pixels, e.g. `1280x720` |
| `--out`, `-o` | `<Title>_<format>_<theme>.mp4` | `.mp4` or `.gif` (e.g. `Pic-de-Cagire_landscape_wood.mp4`) |
| `--out-dir` | next to the GPX | folder for the default file name |
| `--gif` | off | GIF instead of MP4 when `--out` is not given |
| `--fps` | 30 | frames per second; 12 to 20 is plenty for a GIF |
| `--seconds` | 12 | seconds for the track to draw itself |
| `--speed KM_PER_S` | | pace in km of track per second instead of `--seconds` (`1` draws a 12 km hike in 12 s) |
| `--hold-start` / `--hold-end` | 1.5 / 3 | still seconds before and after |
| `--crf` | 18 | H.264 quality for MP4 (lower is better and bigger) |
| `--gif-scale` | 0.5 | GIF size relative to the video size (a 1920 px GIF is huge) |
| `--still SECONDS` | | write one PNG frame at that time instead of a video |
| `--ffmpeg` | found on the `PATH` | ffmpeg executable |

### Drawing

| Option | Default | Effect |
|---|---|---|
| `--theme` | `wood` | any gpx2map theme (`gpx2anim.bat --list-themes`) |
| `--track-color`, `--bg-color`, `--text-color`, `--contours-color`, `--index-color`, `--water-color`, `--water-edge-color`, `--profile-color`, `--curve-color` | theme | colour overrides, `#RRGGBB` or `none` |
| `--set KEY=VALUE` | | any other theme key (`fade`, `grain`, `sat_dim`, `track_halo`...) |
| `--no-labels` / `--map-label-size MM` | labels on | lake names and highest point written on the map |
| `--no-scale-bar` / `--no-north` | off | drop the scale bar / the north arrow |
| `--no-counters` / `--counter-size MM` | counters on, 4 mm | live distance and elevation readout that ticks with the moving head |
| `--track-width MM` | 1.1 | width of the track in plate millimetres (the plate is 320 × 180 mm for 16:9, so 1 mm is 6 px) |
| `--marker-color` / `--marker-size` | track colour / 1.6 | the moving dot at the head of the track and on the profile; `--no-marker` removes it |
| `--fill-alpha` | 0.25 | opacity of the area under the profile curve (0 = none) |
| `--supersample` | 2 | anti-aliasing of the moving parts; `1` is twice as fast |

The pace is constant along the track with a soft start and end. For multi-day trips the days
follow each other without a pause.

## How it works

1. The engine (gpx2core, the gpx2engraving pipeline) lays out a virtual plate with the aspect
   ratio of the video, 6 px per mm: contours, lakes, texts as paths, elevation profile, and the
   ordered track centre line with the cumulative distance at every point.
2. The plate is rendered once in the chosen theme without the track, the profile curve and the
   plate outline: this is the background.
3. Each frame draws the revealed part of the track with Pillow (supersampled, with the theme's
   halo when it has one), the profile curve and the area under it up to the current distance,
   the dots, and the live distance / elevation counters (top-left of the map, read off the profile).
4. Frames are piped to ffmpeg (H.264, `yuv420p`) or quantised to a shared 255-colour palette
   and written as a GIF.

To embed it, `gpx2anim.plan(argv, need_ffmpeg=False)` stops before step 4 and returns a frame
generator with the video settings, so the host can do the encoding.

Rendering takes about a minute for a 15 s clip at 30 fps and 1080p on a laptop.

## Licence

MIT.
