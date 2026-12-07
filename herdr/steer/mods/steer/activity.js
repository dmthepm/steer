// Activity view: paginated GET /api/recent?offset=&limit=25&owner=&kind= with workspace and kind
// filters (All, Decisions, Actions, Alerts, Dumps) and Load more. Clicking a row opens its durable
// read-only Detail receipt (GET /api/item/<code>) with the Follow-up composer.
//
// Mission Control shows the feed as a 340px rail beside the Detail canvas ("split");
// the drawer shows the feed alone and Detail replaces it ("stack").

import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { renderDetailView } from "./cards.js";
import { ACTIVITY_KINDS, mergeRecentPage, recentQuery, stripWirePrefix } from "./steer_core.js";
import { actionButton, relativeTime, semanticColors, tint, workspaceLabel } from "./ui.js";

export function newActivityState() {
  return {
    kind: "all",
    owner: "all",
    items: [],
    total: 0,
    hasMore: false,
    nextOffset: 0,
    loading: false,
    loaded: false,
    error: "",
    seq: 0,
  };
}

/** Fetch the first page (or the next one with append) for the current filters. */
export function loadActivity(v, cx, { append = false } = {}) {
  const api = v.client();
  const a = v.activity;
  if (!api || a.loading) return false;
  const seq = ++a.seq;
  a.loading = true;
  a.error = "";
  cx.notify();
  const q = recentQuery({ offset: append ? a.nextOffset : 0, owner: a.owner, kind: a.kind });
  cx.spawn(async (cx) => {
    try {
      const page = await api.getRecent(q);
      if (v.closed || seq !== a.seq) return;
      const merged = mergeRecentPage({ items: a.items }, page, { append });
      a.items = merged.items;
      a.total = merged.total;
      a.hasMore = merged.hasMore;
      a.nextOffset = merged.nextOffset;
      a.loaded = true;
    } catch (err) {
      if (v.closed || seq !== a.seq) return;
      a.error = err?.message || "Could not load activity.";
    } finally {
      if (!v.closed && seq === a.seq) {
        a.loading = false;
        cx.notify();
      }
    }
  });
  return true;
}

export function setActivityFilter(v, { kind = null, owner = null }, cx) {
  const a = v.activity;
  if (kind !== null && ACTIVITY_KINDS.some((k) => k.id === kind)) a.kind = kind;
  if (owner !== null) a.owner = owner === "all" ? "all" : String(owner || "all").toLowerCase();
  a.items = [];
  a.nextOffset = 0;
  a.hasMore = false;
  a.loading = false;
  loadActivity(v, cx);
}

function rowKindLabel(r) {
  if (r.kind === "dump") return "DUMP";
  if (r.kind === "action") return "ACTION";
  if (r.kind === "notice") return "FYI";
  return "DECISION";
}

function renderFilters(v, t) {
  const a = v.activity;
  const owners = ["all", ...(Array.isArray(v.workspaces) ? v.workspaces : []).map((w) => String(w?.id || "").toLowerCase()).filter(Boolean)];
  const chip = (id, label, active, onClick) => h_flex()
    .id(id)
    .h(22)
    .px(8)
    .items_center()
    .rounded(99)
    .flex_none()
    .bg(active ? tint(t.accent, "24") : t.background)
    .border_1()
    .border_color(active ? t.accent : t.border)
    .cursor_pointer()
    .on_click(onClick)
    .child(div().text_size(10.5).font_semibold().text_color(active ? t.accent : t.muted).child(label));
  return v_flex()
    .w_full()
    .gap(5)
    .flex_none()
    .child(
      h_flex().gap(4).flex_wrap().children(
        ACTIVITY_KINDS.map((k) => chip(`activity-kind-${k.id}`, k.label, a.kind === k.id, (_e, cx) => setActivityFilter(v, { kind: k.id }, cx))),
      ),
    )
    .child(
      h_flex().gap(4).flex_wrap().children(
        owners.map((o) => chip(
          `activity-owner-${o}`,
          o === "all" ? "Every workspace" : workspaceLabel(o, v.workspaces),
          a.owner === o,
          (_e, cx) => setActivityFilter(v, { owner: o }, cx),
        )),
      ),
    );
}

export function renderActivityRow(v, t, r) {
  const sc = semanticColors(t);
  const selected = v.detailCode === r.code;
  const reply = stripWirePrefix(r.reply_text || "");
  const line = reply ? `You: ${reply}` : String(r.summary || "");
  const age = relativeTime(r.resolved_at) || String(r.status || "");
  return h_flex()
    .id(`activity-row-${r.code}`)
    .w_full()
    .items_stretch()
    .rounded(8)
    .bg(selected ? tint(t.accent, "18") : t.background)
    .border_1()
    .border_color(selected ? t.accent : t.border)
    .cursor_pointer()
    .hover((s) => s.bg(selected ? tint(t.accent, "22") : (t.hover || t.raised)))
    .on_click((_e, cx) => v.openDetail(r.code, cx))
    .child(div().w(3).rounded(2).bg(r.kind === "action" ? sc.action : r.kind === "dump" ? t.muted : sc.decision).flex_none())
    .child(
      v_flex()
        .flex_1()
        .min_w(0)
        .px(9)
        .py(6)
        .gap(2)
        .child(
          h_flex()
            .gap(6)
            .items_center()
            .child(div().text_size(11).font_semibold().text_color(t.foreground).child(workspaceLabel(r.owner, v.workspaces)))
            .child(div().text_size(9.5).font_semibold().text_color(t.muted).child(rowKindLabel(r)))
            .child(div().text_size(10).text_color(t.dim || t.muted).child(String(r.code || "")))
            .child(div().flex_1())
            .child(div().text_size(10).text_color(t.dim || t.muted).flex_none().child(age)),
        )
        .child(div().text_size(12).font_semibold().text_color(t.foreground).truncate().child(String(r.subject || "(untitled)")))
        .when(Boolean(line), (el) => el.child(div().text_size(11).text_color(t.muted).truncate().child(line))),
    );
}

function renderFeed(v, t, { width = null } = {}) {
  const a = v.activity;
  const feed = v_flex()
    .id("activity-feed")
    .min_h(0)
    .p(8)
    .gap(6)
    .overflow_y_scrollbar();
  if (width) feed.w(width).h_full().flex_none().border_r(1).border_color(t.border);
  else feed.w_full().flex_1();
  feed.child(renderFilters(v, t));
  if (a.error) feed.child(div().text_size(11).text_color(semanticColors(t).alertUrgent).child(a.error));
  if (a.items.length) {
    feed.children(a.items.map((r) => renderActivityRow(v, t, r)));
  } else if (!a.loading) {
    feed.child(div().p(10).text_size(11.5).text_color(t.muted).child(a.loaded ? "No matching activity yet." : "Loading activity…"));
  }
  if (a.hasMore) {
    const remaining = Math.max(0, a.total - a.items.length);
    feed.child(
      actionButton(t, {
        id: "activity-load-more",
        label: a.loading ? "Loading…" : `Load more (${remaining} remaining)`,
        variant: "secondary",
        disabled: a.loading,
        onClick: (_e, cx) => loadActivity(v, cx, { append: true }),
      }),
    );
  }
  return feed;
}

/** Activity view. layout "split" (Mission Control) or "stack" (drawer). */
export function renderActivityView(v, t, { layout = "split" } = {}) {
  if (layout !== "split") return renderFeed(v, t);
  const canvas = v_flex()
    .id("activity-detail")
    .flex_1()
    .min_w(0)
    .h_full()
    .min_h(0);
  // Detail scrolls its own body and pins its CTA bar; the placeholder sits in a padded canvas.
  if (!(v.detailCode && v.detailItem)) canvas.p(14).overflow_y_scrollbar();
  if (v.detailCode && v.detailItem) {
    canvas.child(renderDetailView(v, t, v.detailItem, { workspaces: v.workspaces, isParked: Boolean(v.detailItem.parked), embedded: true }));
  } else {
    canvas.child(
      v_flex()
        .size_full()
        .items_center()
        .justify_center()
        .gap(4)
        .child(div().text_size(13).font_semibold().text_color(t.foreground).child("Pick something from Activity"))
        .child(div().text_size(11.5).text_color(t.muted).child("Its receipt and a Follow-up composer open here.")),
    );
  }
  return h_flex()
    .id("activity-split")
    .flex_1()
    .min_h(0)
    .w_full()
    .items_stretch()
    .child(renderFeed(v, t, { width: 340 }))
    .child(canvas);
}
