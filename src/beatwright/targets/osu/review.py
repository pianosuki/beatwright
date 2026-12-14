"""Write an offline, script-free report beside the measured sprite stills."""

from __future__ import annotations

from html import escape
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from beatwright.model import JsonObject


def _time(ms: int) -> str:
    return f"{ms // 60000}:{ms // 1000 % 60:02}.{ms % 1000:03}"


def _table(report: JsonObject) -> str:
    rows: list[str] = []
    for name, metric in report["metrics"].items():
        budget = "—"
        if limit := metric["limit"]:
            style = "" if limit["met"] else ' class="fail"'
            budget = (
                f'<span{style} title="{escape(limit["source"])}">'
                f"{limit['kind']} {limit['margin']:+,}</span>"
            )
        rows.append(
            f"<tr><td>{name.replace('_', ' ').capitalize()}</td>"
            f"<td>{metric['baseline']:,}</td><td>{metric['candidate']:,}</td>"
            f"<td>{metric['delta']:+,}</td><td>{budget}</td></tr>"
        )
    return (
        '<div class="metrics"><table><thead><tr><th>Metric</th><th>Baseline</th>'
        "<th>Candidate</th><th>Change</th><th>Room left</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div>"
    )


def _gallery(report: JsonObject) -> str:
    links = []
    captions: dict[int, list[str]] = {}
    for cue in report["cues"]:
        name = escape(cue["id"])
        anchors = []
        for sample in cue["samples"]:
            t = sample["time_ms"]
            label = f"{name} · {sample['pixels_over_threshold']:,} pixels above {cue['threshold']}"
            style = ""
            if t in cue["failed_ms"]:
                label = f"<strong>{label} · over limit</strong>"
                style = ' class="fail"'
            captions.setdefault(t, []).append(label)
            anchors.append(f'<a href="#frame-{t}"{style}>{_time(t)}</a>')
        condition = (
            "observation" if cue["max_pixels"] is None else f"limit {cue['max_pixels']:,} px"
        )
        links.append(f"<p>{name} ({condition}) · {' · '.join(anchors)}</p>")
    pictures = []
    for frame in report["frames"]:
        t = frame["time_ms"]
        images = []
        for label in ("baseline", "candidate", "difference"):
            images.append(
                f'<img class="{label}" alt="{label.capitalize()} at {_time(t)}" '
                f'width="{report["width"]}" height="{report["height"]}" loading="lazy" '
                f'src="{t}-{label}.png">'
            )
        pictures.append(
            f'<figure id="frame-{t}"><figcaption><span>{_time(t)}</span>'
            f"<span>{'<br>'.join(captions[t])}</span></figcaption>{''.join(images)}"
            f"<small>{frame['changed_pixels']:,} changed pixels · largest channel difference "
            f'{frame["max_channel_delta"]} / 255 · <a href="#moments">Cues ↑</a></small></figure>'
        )
    return (
        "".join(links)
        + """
<nav aria-label="Choose the image at every cue">
<label><input type="radio" name="image" id="baseline" checked>Baseline</label>
<label><input type="radio" name="image" id="candidate">Candidate</label>
<label><input type="radio" name="image" id="difference">Difference</label>
</nav>
"""
        + "".join(pictures)
    )


def _playback_table(report: JsonObject) -> str:
    rows = []
    for name, runs in report["playback"]["clients"].items():
        for phase in ("cold_load", "frame_intervals"):
            delta = runs[f"{phase}_delta"]
            for key in ("median_ms", "p95_ms"):
                metric = f"{name} {phase}_{key}"
                label = f"{escape(name)} · {phase.replace('_', ' ')} · {key.removesuffix('_ms')}"
                values = '<td colspan="3">Unavailable</td>'
                if delta is not None:
                    sample = delta[key]
                    values = (
                        f"<td>{sample['baseline']:g}</td><td>{sample['candidate']:g}</td>"
                        f"<td>{sample['delta']:+.4g}</td>"
                    )
                budget = "—"
                if limit := report.get("playback_limits", {}).get(metric):
                    style = ' class="fail"' if limit["met"] is False else ""
                    budget = f'<span{style} title="{escape(limit["source"])}">{limit["kind"]} {limit["max"]:g}</span>'
                if delta is not None or budget != "—":
                    rows.append(f"<tr><td>{label}</td>{values}<td>{budget}</td></tr>")
    if not rows:
        return ""
    return (
        '<div class="metrics"><table><thead><tr><th>Time in ms</th><th>Baseline</th>'
        "<th>Candidate</th><th>Change</th><th>Limit</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div>"
    )


def write_review(root: Path, report: JsonObject) -> None:
    """Render the comparison report using only local images and packaged CSS."""
    style = Path(__file__).with_name("review.css").read_text(encoding="utf-8")
    clients = report["playback"]["clients"]
    evidence = "No playback runs requested. Client performance is unknown."
    if clients:
        evidence = " · ".join(
            f"{escape(label)} load {item['cold_load_status']}, frames {item['frame_intervals_status']}"
            for label, item in clients.items()
        )
    decision = report["decision"]
    verdict = decision["verdict"].capitalize().replace("_", " ")
    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Beatwright · Delivery experiment</title><style>{style}</style></head>
<body><header>Beatwright / Sprite delivery <a href="report.json">Open data ↗</a></header>
<h1>{escape(report["change"])}</h1>
<h2>{verdict}</h2>
<p>{escape(decision["next_step"])}</p>
{_table(report)}
<p>{evidence}</p>
{_playback_table(report)}
<h2 id="moments">Protected moments and observations</h2>
<p>Switch the image at every cue below. The difference picture shows the largest
absolute change in red, green or blue at each pixel. Black means no change.
These offline samples cannot verify motion between frames or client playback.</p>
{_gallery(report)}
</body></html>"""
    (root / "index.html").write_text(html, encoding="utf-8")


def write_search(root: Path, search: JsonObject, reports: dict[str, JsonObject]) -> None:
    """Link the cost table to each candidate's cue comparisons."""
    style = Path(__file__).with_name("review.css").read_text(encoding="utf-8")
    rows: list[str] = []
    names = []
    keys = ("raw_bytes", "archive_bytes", "projected_raw_bytes", "commands")
    for trial in search["candidates"]:
        name = escape(trial["id"])
        names.append(name)
        metrics = trial["metrics"]
        if not rows:
            base = "".join(
                f"<td>{metrics[k]['baseline']:,}</td>" if k in metrics else "<td>—</td>"
                for k in keys
            )
            rows.append(f"<tr><td>Reference</td>{base}<td>0</td><td>0</td><td>—</td></tr>")
        values = "".join(
            f"<td>{metrics[k]['candidate']:,}<br><small>{metrics[k]['delta']:+,}</small></td>"
            if k in metrics
            else "<td>—</td>"
            for k in keys
        )
        note = f" = {escape(trial['same_as'])}" if trial["same_as"] else ""
        decision = escape(trial["verdict"].replace("_", " "))
        worst = (
            f"<br><small>{_time(trial['worst_ms'])}</small>"
            if trial["worst_ms"] is not None
            else ""
        )
        rows.append(
            f'<tr><td><a href="{name}/index.html">{name}</a>{note}</td>{values}'
            f"<td>{trial['max_error']:.4g}{worst}</td><td>{trial['changed_pixels']:,}</td><td>{decision}</td></tr>"
        )
    groups = []
    for kind in ("scenes", "features"):
        groups.append(f"<h2>Bytes saved by {kind[:-1]}</h2>")
        columns = "".join(f"<th>{name}</th>" for name in names)
        groups.append(
            '<div class="metrics"><table><thead><tr><th>Name</th><th>Reference</th>'
            f"<th>Commands</th>{columns}</tr></thead><tbody>"
        )
        for group in zip(*(r["reduction"][kind] for r in reports.values()), strict=True):
            source = group[0]
            label = escape(source["name"] or "(unlabelled)")
            savings = "".join(f"<td>{g['bytes_saved']:,}</td>" for g in group)
            groups.append(
                f"<tr><td>{label}</td><td>{source['bytes']:,}</td>"
                f"<td>{source['commands']:,}</td>{savings}</tr>"
            )
        groups.append("</tbody></table></div>")
    stop = f"<p>Search stopped at {escape(search['stopped'])}.</p>" if search["stopped"] else ""
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Beatwright · Compare exports</title><style>{style}</style></head>
<body><header>Beatwright / Sprite delivery <a href="report.json">Open data ↗</a></header>
<h1>{escape(search["change"])}</h1>
<p>{escape(search["next_step"])}</p>{stop}
<div class="metrics"><table><thead><tr><th>Review</th><th>Raw bytes</th><th>OSZ bytes</th>
<th>Estimated raw after save</th><th>Commands</th><th>Max drift</th><th>Changed pixels</th>
<th>Decision</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>
<p>Drift is the maximum position error in osu! units. Pixel counts sum all sampled frames.
Open a trial to check individual cues. File sizes cannot predict playback speed.</p>
{"".join(groups)}</body></html>"""
    (root / "index.html").write_text(page, encoding="utf-8")
