import { useCallback, useEffect, useState } from "react";

import { eventSequence } from "../lib/eventLink";
import { isView, type View } from "../lib/labels";

export type AppRoute =
  | { kind: "zeus"; threadId?: string }
  | { kind: "context"; docRef?: string }
  | { kind: "settings" }
  | { kind: "run"; runId: string; view: View; eventSeq?: number }
  | { kind: "runs"; projectSlug?: string };

const ROUTE_EVENT = "olympus:routechange";

function decodeSegment(segment: string): string {
  try {
    return decodeURIComponent(segment);
  } catch {
    return segment;
  }
}

export function parseRoute(input: URL | Location): AppRoute {
  const url = input instanceof URL ? input : new URL(input.href);
  const hashView = url.hash.replace(/^#/, "");
  const queryRun = url.searchParams.get("run")?.trim();
  const eventSeq = eventSequence(url.searchParams.get("event"));

  // Backward-compatible deep links: /?run=<runId>&lang=zh#design
  if (queryRun) {
    const view: View = isView(hashView) ? hashView : "topology";
    return {
      kind: "run",
      runId: queryRun,
      view,
      eventSeq: view === "events" ? eventSeq : undefined,
    };
  }

  const trimmedPath = url.pathname.replace(/\/+$/, "") || "/";
  const segments = trimmedPath === "/" ? [] : trimmedPath.slice(1).split("/");

  if (segments[0] === "runs") {
    if (segments.length >= 2 && segments[1]) {
      const runId = decodeSegment(segments[1]);
      const pathView = segments[2] ? decodeSegment(segments[2]) : "";
      const tabParam = url.searchParams.get("tab")?.trim().toLowerCase() ?? "";
      const view: View = isView(hashView)
        ? hashView
        : isView(pathView)
          ? pathView
          : tabParam === "spec"
            ? "design"
            : "topology";
      return {
        kind: "run",
        runId,
        view,
        eventSeq: view === "events" ? eventSeq : undefined,
      };
    }
    return { kind: "runs" };
  }

  if (segments[0] === "projects" && segments[1]) {
    return { kind: "runs", projectSlug: decodeSegment(segments[1]) };
  }

  if (segments[0] === "context") {
    const docRef = url.searchParams.get("doc")?.trim() || undefined;
    return { kind: "context", docRef };
  }

  if (segments[0] === "settings") {
    return { kind: "settings" };
  }

  if (segments[0] === "threads" && segments[1]) {
    return { kind: "zeus", threadId: decodeSegment(segments[1]) };
  }

  return { kind: "zeus" };
}

export function formatRouteUrl(route: AppRoute, currentHref?: string): string {
  const base =
    currentHref ??
    (typeof window !== "undefined" ? window.location.href : "http://localhost/");
  const url = new URL(base);
  const preservedParams = new URLSearchParams();
  const lang = url.searchParams.get("lang");
  const nosse = url.searchParams.get("nosse");
  if (lang) preservedParams.set("lang", lang);
  if (nosse) preservedParams.set("nosse", nosse);

  let pathname = "/";
  let hash = "";

  if (route.kind === "zeus") {
    pathname = route.threadId
      ? `/threads/${encodeURIComponent(route.threadId)}`
      : "/";
  } else if (route.kind === "context") {
    pathname = "/context";
    if (route.docRef) preservedParams.set("doc", route.docRef);
  } else if (route.kind === "settings") {
    pathname = "/settings";
  } else if (route.kind === "runs") {
    pathname = route.projectSlug
      ? `/projects/${encodeURIComponent(route.projectSlug)}`
      : "/runs";
  } else {
    pathname = `/runs/${encodeURIComponent(route.runId)}/${route.view}`;
    if (route.view === "events" && route.eventSeq && route.eventSeq > 0) {
      preservedParams.set("event", String(route.eventSeq));
    }
    hash = `#${route.view}`;
  }

  const query = preservedParams.toString();
  return `${pathname}${query ? `?${query}` : ""}${hash}`;
}

export function routesEqual(a: AppRoute, b: AppRoute): boolean {
  if (a.kind !== b.kind) return false;
  if (a.kind === "zeus" && b.kind === "zeus") {
    return (a.threadId ?? "") === (b.threadId ?? "");
  }
  if (a.kind === "context" && b.kind === "context") {
    return (a.docRef ?? "") === (b.docRef ?? "");
  }
  if (a.kind === "settings" && b.kind === "settings") {
    return true;
  }
  if (a.kind === "runs" && b.kind === "runs") {
    return (a.projectSlug ?? "") === (b.projectSlug ?? "");
  }
  if (a.kind === "run" && b.kind === "run") {
    return (
      a.runId === b.runId &&
      a.view === b.view &&
      (a.eventSeq ?? undefined) === (b.eventSeq ?? undefined)
    );
  }
  return false;
}

export function navigateRoute(
  route: AppRoute,
  options: { replace?: boolean } = {},
): void {
  if (typeof window === "undefined") return;
  const target = formatRouteUrl(route, window.location.href);
  const current = `${window.location.pathname}${window.location.search}${window.location.hash}`;
  if (target !== current) {
    if (options.replace) {
      window.history.replaceState(window.history.state, "", target);
    } else {
      window.history.pushState(window.history.state, "", target);
    }
  }
  window.dispatchEvent(new CustomEvent<AppRoute>(ROUTE_EVENT, { detail: route }));
}

export function useAppRoute(): {
  route: AppRoute;
  navigate: (next: AppRoute, options?: { replace?: boolean }) => void;
} {
  const [route, setRoute] = useState<AppRoute>(() =>
    typeof window === "undefined" ? { kind: "zeus" } : parseRoute(window.location),
  );

  useEffect(() => {
    const sync = () => {
      const next = parseRoute(window.location);
      setRoute((prev) => (routesEqual(prev, next) ? prev : next));
    };
    const onCustom = (event: Event) => {
      const detail = (event as CustomEvent<AppRoute>).detail;
      if (detail) {
        setRoute((prev) => (routesEqual(prev, detail) ? prev : detail));
      } else {
        sync();
      }
    };
    window.addEventListener("popstate", sync);
    window.addEventListener("hashchange", sync);
    window.addEventListener(ROUTE_EVENT, onCustom);
    return () => {
      window.removeEventListener("popstate", sync);
      window.removeEventListener("hashchange", sync);
      window.removeEventListener(ROUTE_EVENT, onCustom);
    };
  }, []);

  const navigate = useCallback(
    (next: AppRoute, options?: { replace?: boolean }) => {
      navigateRoute(next, options);
    },
    [],
  );

  return { route, navigate };
}
