import type {
  EscalationView,
  ZeusAttachmentView,
  ZeusDelegationView,
  ZeusDigestView,
  ZeusMessageView,
  ZeusStreamSnapshot,
} from "../../api/zeusClient";
import type { AppRoute } from "../../state/routes";
import type { Theme } from "../../state/workbench";

export interface NyxOpenRequest {
  tab?: "profile" | "projects" | "lessons" | "search";
  docRef?: string;
  searchQuery?: string;
}

export interface ZeusShellProps {
  activeMode: "zeus" | "context" | "settings";
  threadId?: string;
  contextDocRef?: string;
  contextSearchQuery?: string;
  onConsumeContextDeepLink?: () => void;
  sse: boolean;
  theme: Theme;
  onToggleTheme: () => void;
  onSetTheme: (theme: Theme) => void;
  onNavigate: (route: AppRoute, options?: { replace?: boolean }) => void;
  onOpenNyx: (req?: NyxOpenRequest) => void;
  onStreamSnapshotChange?: (
    snapshot: ZeusStreamSnapshot | null,
    extraDelegations?: readonly ZeusDelegationView[],
  ) => void;
  pendingFocusEscalationDock?: boolean;
  onConsumeFocusEscalationDock?: () => void;
  onToast?: (message: string) => void;
}

export type TimelineItem =
  | { kind: "message"; sortKey: string; rank: number; data: ZeusMessageView }
  | { kind: "delegation"; sortKey: string; rank: number; data: ZeusDelegationView }
  | { kind: "escalation"; sortKey: string; rank: number; data: EscalationView }
  | { kind: "digest"; sortKey: string; rank: number; data: ZeusDigestView };

export type ComposerAttachmentItem = {
  localId: string;
  file: File;
  name: string;
  previewUrl: string;
  status: "uploading" | "ready" | "error";
  attachment?: ZeusAttachmentView;
  error?: string;
};

export type LightboxAttachment = {
  url: string;
  name: string;
  mimeType?: string;
  sizeBytes?: number;
};
