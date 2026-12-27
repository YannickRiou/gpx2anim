#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gpx2anim — animate a GPX hike as a GIF or MP4: the track draws itself over the IGN contour
map while the elevation profile fills up, in 16:9 (1920x1080), square (1080x1080) or
vertical (1080x1920).

The pipeline (engine.py) and the themes (render.py) come from the gpx2core repository,
included here as the git submodule core/ (clone with --recursive). Same options as
gpx2engraving / gpx2map for the content, plus the timeline, the video format and colours.

    python gpx2anim.py hike.gpx -t "Pic de Cagire" -o cagire.mp4
    python gpx2anim.py day1.gpx day2.gpx -t "Col de Joclar" --format portrait --theme satellite -o joclar.gif
    python gpx2anim.py hike.gpx -t "Pic de Cagire" --speed 1.5 --theme midnight --track-color #DBE64C -o cagire.mp4

MP4 needs ffmpeg (on the PATH, --ffmpeg, the FFMPEG variable, or the imageio-ffmpeg package);
GIF needs nothing else.
"""

import os
import shutil
import subprocess
import sys
from types import SimpleNamespace

import numpy as np

CORE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "core")
if not os.path.isfile(os.path.join(CORE, "engine.py")):
    sys.exit("core/engine.py is missing: run `git submodule update --init` "
             "(or clone with --recursive) to fetch gpx2core.")
sys.path.insert(0, CORE)
import engine   # noqa: E402
import render   # noqa: E402

log = engine.log

# video size in pixels per format; the virtual plate is drawn at PX_PER_MM
FORMATS = {"landscape": (1920, 1080), "square": (1080, 1080), "portrait": (1080, 1920)}
PX_PER_MM = 6.0


def find_ffmpeg(explicit):
    for cand in (explicit, os.environ.get("FFMPEG"), shutil.which("ffmpeg")):
        if cand and (os.path.isfile(cand) or shutil.which(cand)):
            return cand
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


# ----------------------------------------------------------------------------
# Geometry from the plate metadata
# ----------------------------------------------------------------------------
class Route:
    """Track centre line in plate mm with cumulative distance, plus the profile mapping."""

    def __init__(self, meta):
        self.segments = [np.asarray(seg, dtype=float) for seg in meta["track"] if len(seg) >= 2]
        if not self.segments:
            raise SystemExit("No usable track")
        self.total = float(max(s[-1, 2] for s in self.segments))
        prof = meta.get("profile")
        self.profile = None
        if prof:
            x0, y0, x1, y1 = prof["rect_mm"]
            self.profile = dict(x0=x0, y0=y0, x1=x1, y1=y1, curve=np.asarray(prof["curve_mm"], dtype=float),
                                dist=float(meta.get("distance_m") or self.total),
                                ele_lo=float(prof["ele_lo"]), ele_hi=float(prof["ele_hi"]))

    def elevation(self, phead):
        """Ground elevation (m) from a point (x, y) on the profile curve."""
        p = self.profile
        if not p or phead is None or p["y1"] == p["y0"]:
            return None
        return p["ele_lo"] + (p["y1"] - phead[1]) / (p["y1"] - p["y0"]) * (p["ele_hi"] - p["ele_lo"])

    def revealed(self, d):
        """Per segment, the points with cumulative distance <= d, plus the interpolated head."""
        out, head = [], None
        for s in self.segments:
            if s[0, 2] > d:
                break
            if s[-1, 2] <= d:
                out.append(s[:, :2])
                head = s[-1, :2]
                continue
            k = max(int(np.searchsorted(s[:, 2], d)), 1)
            t = (d - s[k - 1, 2]) / max(s[k, 2] - s[k - 1, 2], 1e-9)
            h = s[k - 1, :2] + t * (s[k, :2] - s[k - 1, :2])
            out.append(np.vstack([s[:k, :2], h]))
            head = h
            break
        return out, head

    def profile_revealed(self, d):
        """Profile curve points up to distance d, and the head point on the curve."""
        p = self.profile
        if not p:
            return None, None
        c = p["curve"]
        xh = p["x0"] + min(d / p["dist"], 1.0) * (p["x1"] - p["x0"])
        k = int(np.searchsorted(c[:, 0], xh))
        yh = float(np.interp(xh, c[:, 0], c[:, 1]))
        pts = np.vstack([c[:k], [[xh, yh]]]) if k > 0 else np.array([[xh, yh]])
        return pts, (xh, yh)


def ease(t):
    """Soft start and end, otherwise near-constant pace."""
    t = min(max(t, 0.0), 1.0)
    return t * t * (3 - 2 * t) * 0.35 + t * 0.65


# ----------------------------------------------------------------------------
# Frames
# ----------------------------------------------------------------------------
class FrameMaker:
    def __init__(self, background, route, theme, px_per_mm, track_width_mm, marker=True, ss=2,
                 marker_color=None, marker_size=1.6, fill_alpha=0.25,
                 counters=True, counter_size_mm=4.0, font_path=None, lang="en", map_mm=None):
        from PIL import Image
        self.bg = Image.fromarray(background).convert("RGBA")
        self.W, self.H = self.bg.size
        self.route, self.th, self.k, self.ss = route, theme, px_per_mm, ss
        self.track_w = max(2.0, track_width_mm * px_per_mm)
        self.marker = marker
        self.marker_color = marker_color or theme["track"]
        self.marker_size = marker_size
        self.fill_alpha = int(round(255 * min(max(fill_alpha, 0.0), 1.0)))
        self.counters = counters and map_mm is not None
        self.counter_size_mm = counter_size_mm
        self.lang = lang or "en"
        self.map_mm = map_mm
        self._font_path, self._fonts = font_path, {}

    @staticmethod
    def _rgb(color, alpha=255):
        c = color.lstrip("#")
        r, g, b = (int(c[i:i + 2], 16) for i in (0, 2, 4))
        a = int(c[6:8], 16) if len(c) == 8 else alpha
        return (r, g, b, a)

    def _font(self, size_px):
        from PIL import ImageFont
        key = int(size_px)
        if key not in self._fonts:
            try:
                self._fonts[key] = ImageFont.truetype(self._font_path, key) if self._font_path else ImageFont.load_default()
            except Exception:
                self._fonts[key] = ImageFont.load_default()
        return self._fonts[key]

    def _num(self, value, unit, decimals):
        """Localised number, e.g. '6.2 km' / '6,2 km', '1,850 m' / '1 850 m'."""
        s = f"{value:.{decimals}f}"
        if decimals == 0:
            s = f"{int(round(value)):,}".replace(",", " " if self.lang == "fr" else ",")
        elif self.lang == "fr":
            s = s.replace(".", ",")
        return f"{s} {unit}"

    def _polyline(self, dr, pts_mm, width, fill):
        pts = [(float(x) * self.k * self.ss, float(y) * self.k * self.ss) for x, y in pts_mm]
        if len(pts) == 1:
            pts = pts * 2
        dr.line(pts, fill=fill, width=int(round(width)), joint="curve")
        r = width / 2
        for x, y in (pts[0], pts[-1]):          # round caps
            dr.ellipse([x - r, y - r, x + r, y + r], fill=fill)

    def frame(self, d):
        from PIL import Image, ImageDraw
        ss, k, th = self.ss, self.k, self.th
        ov = Image.new("RGBA", (self.W * ss, self.H * ss), (0, 0, 0, 0))
        dr = ImageDraw.Draw(ov)
        segs, head = self.route.revealed(d)
        w = self.track_w * ss
        if th.get("track_halo"):
            for s in segs:
                self._polyline(dr, s, w + 1.0 * k * ss, self._rgb(th["track_halo"]))
        for s in segs:
            self._polyline(dr, s, w, self._rgb(th["track"]))
        # profile: area under the revealed curve, the curve, and the head dot
        pts, phead = self.route.profile_revealed(d)
        if pts is not None and len(pts) >= 2:
            p = self.route.profile
            if self.fill_alpha:
                poly = [(x * k * ss, y * k * ss) for x, y in pts] + [(phead[0] * k * ss, p["y1"] * k * ss),
                                                                    (p["x0"] * k * ss, p["y1"] * k * ss)]
                dr.polygon(poly, fill=self._rgb(th["curve"], self.fill_alpha))
            self._polyline(dr, pts, 0.3 * k * ss, self._rgb(th["curve"]))
        if self.marker:
            r = self.track_w * self.marker_size * ss
            edge = self._rgb(th["bg"])
            for pt in ([head] if head is not None else []) + ([phead] if phead else []):
                x, y = pt[0] * k * ss, pt[1] * k * ss
                dr.ellipse([x - r - 2 * ss, y - r - 2 * ss, x + r + 2 * ss, y + r + 2 * ss], fill=edge)
                dr.ellipse([x - r, y - r, x + r, y + r], fill=self._rgb(self.marker_color))
        # live counters (distance covered, current elevation), top-left of the map window
        if self.counters:
            mx, my, mw, mh = self.map_mm
            size_px = self.counter_size_mm * k * ss
            font = self._font(size_px)
            fill, halo = self._rgb(th["text"]), self._rgb(th["map_bg"] or th["bg"])
            sw = max(1, int(size_px * 0.16))
            x0 = (mx + self.counter_size_mm * 0.6) * k * ss
            y0 = (my + self.counter_size_mm * 0.6) * k * ss
            lines = [self._num(d / 1000.0, "km", 1)]
            ele = self.route.elevation(phead)
            if ele is not None:
                lines.append(self._num(ele, "m", 0))
            for n, line in enumerate(lines):
                dr.text((x0, y0 + n * size_px * 1.15), line, font=font, fill=fill,
                        anchor="lt", stroke_width=sw, stroke_fill=halo)
        if ss > 1:
            ov = ov.resize((self.W, self.H), Image.LANCZOS)
        return Image.alpha_composite(self.bg, ov).convert("RGB")


# ----------------------------------------------------------------------------
# Encoders
# ----------------------------------------------------------------------------
def write_mp4(frames, path, size, fps, ffmpeg, crf=18):
    W, H = size
    cmd = [ffmpeg, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
           "-r", str(fps), "-i", "-", "-c:v", "libx264", "-preset", "medium", "-crf", str(crf),
           "-pix_fmt", "yuv420p", "-movflags", "+faststart", path]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for im in frames:
        proc.stdin.write(im.tobytes())
    proc.stdin.close()
    if proc.wait() != 0:
        raise SystemExit("ffmpeg failed")


def write_gif(frames, path, fps, scale):
    from PIL import Image
    ims, palette = [], None
    for im in frames:
        if scale != 1.0:
            im = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))), Image.LANCZOS)
        if palette is None:
            palette = im.quantize(colors=255, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
            ims.append(palette)
        else:
            ims.append(im.quantize(palette=palette, dither=Image.Dither.FLOYDSTEINBERG))
    ims[0].save(path, save_all=True, append_images=ims[1:], duration=int(round(1000 / fps)), loop=0,
                optimize=True)


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------
def plan(argv=None, need_ffmpeg=True):
    """Parse the options, build the plate and the background; returns None when there is nothing
    left to encode (--list-themes, --still), otherwise a types.SimpleNamespace with:
      frames     zero-argument callable returning a generator of PIL RGB images (one per video frame)
      n          number of frames
      out        output path (.mp4 or .gif)
      ext        ".mp4" or ".gif"
      size       (W, H) in pixels
      fps        frames per second
      gif_scale  GIF size relative to the video size
      crf        H.264 quality
      ffmpeg     ffmpeg executable, or None (always None when need_ffmpeg is False)
    """
    if "--list-themes" in (sys.argv[1:] if argv is None else argv):
        render.print_themes()
        return
    ap = engine.build_parser(add_output=False, description="GPX -> animated GIF / MP4: the track draws itself over "
                                                            "the contour map while the elevation profile fills up.")
    g = ap.add_argument_group("video")
    g.add_argument("--out", "-o", help="output .mp4 or .gif (default: <Title>_<format>_<theme>.mp4 next to the first GPX)")
    g.add_argument("--out-dir", help="folder for the default file name")
    g.add_argument("--gif", action="store_true", help="write a GIF instead of an MP4 when --out is not given")
    g.add_argument("--video-size", metavar="WxH", help="custom size in pixels (e.g. 1280x720); otherwise --format "
                                                        "gives landscape 1920x1080, square 1080x1080, portrait 1080x1920")
    g.add_argument("--fps", type=int, default=30, help="frames per second (12 to 20 is plenty for a GIF)")
    g.add_argument("--seconds", type=float, default=12.0, help="seconds for the track to draw itself")
    g.add_argument("--speed", type=float, metavar="KM_PER_S",
                   help="pace in km of track per second of video; overrides --seconds")
    g.add_argument("--hold-start", type=float, default=1.5, help="still seconds before the track starts")
    g.add_argument("--hold-end", type=float, default=3.0, help="still seconds after the track is complete")
    g.add_argument("--no-marker", action="store_true", help="no moving dot at the head of the track")
    g.add_argument("--marker-color", metavar="COLOUR", help="colour of the moving dot (default: track colour)")
    g.add_argument("--marker-size", type=float, default=1.6, help="dot radius, in track widths")
    g.add_argument("--no-counters", action="store_true",
                   help="no live distance / elevation readout on the map")
    g.add_argument("--counter-size", type=float, default=4.0, metavar="MM",
                   help="size of the live counters in plate mm")
    g.add_argument("--fill-alpha", type=float, default=0.25, help="opacity of the area under the profile (0 = none)")
    g.add_argument("--supersample", type=int, default=2, help="anti-aliasing of the moving parts (1 = twice as fast)")
    g.add_argument("--gif-scale", type=float, default=0.5, help="GIF size relative to the video size")
    g.add_argument("--crf", type=int, default=18, help="H.264 quality for MP4 (lower = better, bigger)")
    g.add_argument("--still", type=float, metavar="SECONDS", help="write one PNG frame at that time instead of a video")
    g.add_argument("--ffmpeg", help="ffmpeg executable for MP4 output")
    render.add_theme_options(ap)
    args = ap.parse_args(argv)
    if args.speed is not None and args.speed <= 0:
        ap.error("--speed must be positive")
    themes = render.theme_list(args.theme)
    if len(themes) != 1:
        ap.error("one theme at a time for an animation")
    theme = render.resolve_theme(themes[0], render.overrides_from_args(args))

    # ---- video size -> virtual plate in mm (the engine lays the plate out, texts scale with it) ----
    if args.video_size:
        W, H = (int(v) for v in args.video_size.lower().split("x"))
    else:
        fmt = args.format if args.format in FORMATS else "landscape"
        W, H = FORMATS[fmt]
    W -= W % 2; H -= H % 2                        # even sizes for yuv420p
    args.size = (W / PX_PER_MM, H / PX_PER_MM)

    # ---- output ----
    ext = os.path.splitext(args.out)[1].lower() if args.out else (".gif" if args.gif else ".mp4")
    if args.still is None and ext not in (".mp4", ".gif"):
        ap.error("--out must end with .mp4 or .gif")
    use_ffmpeg = need_ffmpeg and ext == ".mp4" and args.still is None
    ffmpeg = find_ffmpeg(args.ffmpeg) if use_ffmpeg else None
    if use_ffmpeg and not ffmpeg:
        raise SystemExit("ffmpeg not found for MP4 output: install it (or `pip install imageio-ffmpeg`), "
                         "pass --ffmpeg, or write a .gif instead")

    # ---- the plate (engine) and its static rendering (render) ----
    plate = engine.build(args)
    if not args.out:
        out_dir = args.out_dir or os.path.dirname(os.path.abspath(args.gpx[0]))
        os.makedirs(out_dir, exist_ok=True)
        shape = f"{W}x{H}" if args.video_size else (args.format if args.format in FORMATS else "landscape")
        args.out = os.path.join(out_dir, f"{plate.slug}_{shape}_{themes[0]}{ext}")
    route = Route(plate.meta)
    curve = np.asarray(plate.meta["profile"]["curve_mm"]) if plate.meta.get("profile") else None

    def is_curve(name, xy):   # the profile curve is animated, not part of the background
        return (name == "profile" and curve is not None and len(xy) == len(curve)
                and np.allclose(xy[0], curve[0], atol=0.02) and np.allclose(xy[-1], curve[-1], atol=0.02))

    log(f"Background: {themes[0]}, {W}x{H} px")
    bg = render.render_array(plate, theme, dpi=W / (plate.W / 25.4),
                             exclude=("frame", "track", "track_line", "profile_fill"),
                             skip_polyline=is_curve, cache_dir=args.cache_dir,
                             labels=not args.no_labels, label_size_mm=args.map_label_size,
                             scale_bar=not args.no_scale_bar, north=not args.no_north)
    if bg.shape[1] != W or bg.shape[0] != H:
        from PIL import Image
        bg = np.asarray(Image.fromarray(bg).resize((W, H), Image.LANCZOS))
    maker = FrameMaker(bg, route, theme, W / plate.W, args.track_width, marker=not args.no_marker,
                       ss=max(1, args.supersample),
                       marker_color=render.parse_color(args.marker_color) if args.marker_color else None,
                       marker_size=args.marker_size, fill_alpha=args.fill_alpha,
                       counters=not args.no_counters, counter_size_mm=args.counter_size,
                       font_path=plate.meta.get("fonts", {}).get("body"), lang=plate.meta.get("lang", "en"),
                       map_mm=plate.meta["map_mm"])

    # ---- timeline ----
    if args.speed:
        args.seconds = route.total / 1000.0 / args.speed
        log(f"Pace {args.speed:g} km/s: the track draws itself in {args.seconds:.1f} s")
    total_s = args.hold_start + args.seconds + args.hold_end

    def dist_at(t_s):
        return ease((t_s - args.hold_start) / args.seconds) * route.total

    if args.still is not None:
        png = args.out if ext == ".png" else os.path.splitext(args.out)[0] + f"_{args.still:g}s.png"
        maker.frame(dist_at(args.still)).save(png)
        log(f"Still frame: {png}")
        return

    n = int(round(total_s * args.fps))
    log(f"Frames: {n} at {args.fps} fps ({total_s:g} s), track {route.total / 1000:.1f} km")

    def frames():
        for i in range(n):
            if i % max(1, n // 10) == 0:
                log(f"  {100 * i // n:3d} %")
            yield maker.frame(dist_at(i / args.fps))

    return SimpleNamespace(frames=frames, n=n, out=args.out, ext=ext, size=(W, H), fps=args.fps,
                           gif_scale=args.gif_scale, crf=args.crf, ffmpeg=ffmpeg)


def main():
    job = plan()
    if job is None:
        return
    if job.ext == ".mp4":
        write_mp4(job.frames(), job.out, job.size, job.fps, job.ffmpeg, crf=job.crf)
    else:
        write_gif(job.frames(), job.out, job.fps, job.gif_scale)
    log(f"Written: {job.out} ({os.path.getsize(job.out) / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
