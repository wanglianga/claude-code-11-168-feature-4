export type Role = "HOST" | "PARTICIPANT";
export type MemberStatus = "WAITING" | "ADMITTED" | "REMOVED";

export interface MeetingInfo {
  id: string;
  title: string;
  inviteCode: string;
  hostId: string;
  ip: string;
  ended: boolean;
  hostConnected: boolean;
  createdAt: number;
}

export interface Member {
  id: string;
  name: string;
  role: Role;
  status: MemberStatus;
  online: boolean;
  joinedAt: number;
  isCaptioner?: boolean;
  admitted: boolean;
}

export interface DeckSummary {
  id: string;
  title: string;
  status: "ACTIVE" | "CANDIDATE";
  pageCount: number;
  fromTransport: boolean;
  source: string;
  createdAt: number;
  activatedAt: number | null;
}

export interface PageMeta {
  page: number;
  kind: "SVG" | "IMAGE";
  mime: string;
  width: number;
  height: number;
  title: string;
  text: string;
  size: number;
  sha: string;
}

export interface DeckMeta {
  deckId: string;
  title: string;
  status: "ACTIVE" | "CANDIDATE";
  fromTransport: boolean;
  source: string;
  pageCount: number;
  width: number;
  height: number;
  byteSize: number;
  pages: PageMeta[];
}

export interface Pointer {
  deckId: string;
  page: number;
  x: number;
  y: number;
}

export interface ShareState {
  deckId: string | null;
  page: number;
  rev: number;
  pointer: Pointer | null;
  controlKind: "HOST" | "DELEGATED";
  controllerId: string | null;
  hostConnected: boolean;
  controlAlert: boolean;
  handover: { fromUserId: string; toUserId: string } | null;
}

export interface TransferState {
  mode: "FOLLOW" | "SELF";
  loadedPages: number[];
  queue: number[];
  ready: boolean;
  cancelled: boolean;
  pausedUntil: number;
  strategy: string;
}

export interface PrepParams {
  strategy: string;
  windowOffsets: number[];
  pageSize: number;
  pageCount: number;
  throughputBps: number;
  perPageSeconds: number;
  fullDeckBytes: number;
  fullDeckSeconds: number;
  nearWindowBytes: number;
  nearWindowSeconds: number;
  startPage: number;
  jumpPage: number;
  jumpAtSeconds: number;
  joinWindowPages: number[];
  jumpWindowPages: number[];
}

export interface Snapshot {
  meeting: MeetingInfo;
  members: Member[];
  decks: DeckSummary[];
  share: ShareState;
  transfers: Record<string, Record<string, TransferState>>;
  prep: PrepParams;
  serverTime: number;
  me: { id: string; name: string; role: Role; status: MemberStatus; isCaptioner?: boolean };
  inviteCode: string;
  captions?: CaptionsState;
}

export interface Marker {
  id: string;
  deckId: string;
  page: number;
  note: string;
  createdAt: number;
}

/* ---------------------------------------------------------------- captions */
export type CaptionStatus = "TEMP" | "FINAL";

export interface CaptionLine {
  id: string;
  roomId: string;
  fragmentNo: number;
  speakerId: string | null;
  speakerName: string;
  startMs: number;
  endMs: number;
  status: CaptionStatus;
  text: string;
  baseText: string;
  finalText: string | null;
  finalized: boolean;
  errataId: string | null;
  firstStatus: CaptionStatus;
  firstReadableAt: number;
  updates: number;
  late: boolean;
  arrivalSeq: number;
}

export interface CaptionGap {
  id: string;
  roomId: string;
  fragmentNo: number;
  detectedAt: number;
  retransmitRequested: number;
}

export interface CaptionEvent {
  id: string;
  roomId: string;
  sourceKind: "CAPTIONER" | "SIMULATOR";
  sourceLabel: string;
  speakerName: string;
  fragmentNo: number;
  startMs: number;
  endMs: number;
  revision: number;
  status: CaptionStatus;
  text: string;
  arrivalSeq: number;
  verdict: "APPLIED" | "DUPLICATE" | "STALE" | "REJECTED";
  reason: string | null;
  recvAt: number;
}

export interface CaptionRoom {
  id: string;
  kind: "MAIN" | "RESTRICTED";
  label: string;
  members: { userId: string; name: string; revoked: boolean }[];
}

export interface CaptionRequest {
  id: string;
  fragmentId: string;
  fragmentNo: number | null;
  fragmentText: string;
  fragmentFinal: string | null;
  fragmentSpeaker: string;
  finalized: boolean;
  requesterId: string;
  requesterName: string;
  kind: "CONTENT" | "SPEAKER";
  detail: string;
  proposedText: string | null;
  proposedSpeakerId: string | null;
  proposedSpeakerName: string | null;
  basis: string;
  status: "PENDING" | "APPROVED" | "REJECTED";
  resolvedBy: string | null;
  resolvedAt: number | null;
  createdAt: number;
}

export interface CaptionCitation {
  id: string;
  fragmentId: string;
  text: string;
  status: "TEMP" | "FINAL" | "ERRATA";
  speakerLabel: string;
  startMs: number;
  needsReview: boolean;
  reviewNote: string | null;
  createdAt: number;
}

export interface CaptionStats {
  fragments: number;
  firstDisplays: number;
  corrections: number;
  events: number;
  applied: number;
  duplicates: number;
  stale: number;
  rejected: number;
  gaps: number;
}

export interface CaptionSim {
  running: boolean;
  paused?: boolean;
  scenario: string | null;
  scenarioLabel?: string;
  clockMs?: number;
  totalMs?: number;
  injected?: number;
  total?: number;
}

export interface CaptionsState {
  protocol: string;
  rooms: CaptionRoom[];
  lines: CaptionLine[];
  gaps: CaptionGap[];
  requests: CaptionRequest[];
  citations: CaptionCitation[];
  events: CaptionEvent[];
  stats: CaptionStats;
  captionStartAt: number | null;
  isCaptioner: boolean;
  sim: CaptionSim;
}

export interface CaptionScenario {
  name: string;
  label: string;
  desc: string;
}

export interface FragmentHistory extends CaptionLine {
  revisions: {
    revision: number;
    status: CaptionStatus;
    text: string;
    verdict: string;
    reason: string | null;
    sourceKind: string;
    sourceLabel: string;
    speakerName: string;
    recvAt: number;
  }[];
  errata: {
    id: string;
    kind: "CONTENT" | "SPEAKER";
    oldText: string;
    newText: string;
    oldSpeaker: string;
    newSpeaker: string;
    basis: string;
    approvedBy: string;
    createdAt: number;
  }[];
}
