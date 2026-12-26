"""Render the default benchmark from the recorded iterations."""

import sqlite3

import matplotlib.pyplot as plt

with sqlite3.connect("file:runs/demo/ledger.sqlite?mode=ro", uri=True) as db:
    rows = db.execute("""SELECT sim_time,dt_used,sub_iter_k,residual_norm,status
        FROM tsl_state_records WHERE sub_iter_k>0 ORDER BY tx_id""").fetchall()
fig, ax = plt.subplots(figsize=(11, 3.7), layout="constrained")
ink = "#18314a"
ax.set_yscale("log")
ax.set_ylim(1e-6, 2)
ax.set_axisbelow(True)
ax.grid(axis="y", color="#e1e7eb")
ax.axhline(1e-4, ls=":", color=ink)
ticks = []
labels = []
for i, (t, dt, k, r, status) in enumerate(rows):
    if k == 1:
        start = i
    if status == "TENTATIVE" or (i + 1 < len(rows) and rows[i + 1][2] != 1):
        continue
    failed = status == "ROLLED_BACK"
    color = "#be4926" if failed else "#00796d"
    ax.plot(
        range(start, i + 1),
        [x[3] for x in rows[start : i + 1]],
        "o--" if failed else "o-",
        color=color,
        lw=2,
        ms=5,
    )
    ticks.append((start + i) / 2)
    labels.append(f"{t:.2f} s\n" + ("Rollback" if failed else f"dt = {dt:.2f}"))
    if failed:
        ax.axvspan(start - 0.45, i + 0.45, color=color, alpha=0.07)
ax.set_xticks(ticks, labels)
ax.set_ylabel("Relative displacement residual", color=ink)
ax.set_title(
    "The 0.20 s attempt fails. Four smaller steps complete the run.",
    loc="left",
    color=ink,
    pad=16,
    weight="bold",
    fontsize=15,
)
ax.spines[:].set_visible(False)
ax.tick_params(length=0, pad=7, colors=ink)
ax.get_xticklabels()[1].set_color("#be4926")
fig.savefig("trace.png", dpi=150)
