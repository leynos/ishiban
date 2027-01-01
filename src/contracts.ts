/** @file Validated public session and collector projections shared by the UI. */
import {Option, Schema, SchemaGetter} from 'effect';

export const CursorSchema = Schema.Number.check(
  Schema.isInt(),
  Schema.isGreaterThanOrEqualTo(0),
  Schema.isLessThanOrEqualTo(Number.MAX_SAFE_INTEGER)
);

// Legacy journal rows can contain integers outside the JavaScript range.
// Drop just that optional fact and keep the rest of the projection readable.
const StoredDuration = Schema.Number.check(Schema.makeFilter(Number.isInteger)).pipe(
  Schema.decodeTo(CursorSchema, {
    decode: SchemaGetter.transformOptional((value) =>
      Option.filter((n: number) => Number.isSafeInteger(n) && n >= 0)(value)
    ),
    encode: SchemaGetter.passthrough()
  })
);

export const TurnSchema = Schema.Struct({
  userTurnId: Schema.String,
  assistantTurnId: Schema.optional(Schema.NullOr(Schema.String)),
  state: Schema.String,
  durationMs: Schema.optional(StoredDuration),
  error: Schema.optional(Schema.NullOr(Schema.String))
});
export const PullRequestSchema = Schema.Struct({
  url: Schema.String,
  title: Schema.NullOr(Schema.String),
  status: Schema.String,
  baseRefName: Schema.optional(Schema.NullOr(Schema.String)),
  defaultBranchName: Schema.optional(Schema.NullOr(Schema.String)),
  hasCodeRabbitReview: Schema.optional(Schema.Boolean),
  inferredFrom: Schema.optional(Schema.NullOr(Schema.String))
});
const BackgroundTaskSourceSchema = Schema.Literals(['automation', 'schedule', 'native_background']);
const NavigationSchema = Schema.Struct({
  kind: Schema.Literals(['lody-web', 'lody-native']),
  workspace: Schema.String,
  externalId: Schema.String
});
const SessionActionSchema = Schema.Literals(['activity', 'agent', 'recency', 'history', 'open']);
export const SessionSchema = Schema.Struct({
  sessionId: Schema.String,
  providerInstance: Schema.optional(Schema.String),
  isPrimarySource: Schema.optional(Schema.Boolean),
  navigation: Schema.optional(Schema.NullOr(NavigationSchema)),
  supportedActions: Schema.optional(Schema.Array(SessionActionSchema)),
  parentSessionId: Schema.optional(Schema.NullOr(Schema.String)),
  createdAt: Schema.optional(Schema.NullOr(Schema.String)),
  machineId: Schema.String,
  title: Schema.String,
  archived: Schema.Boolean,
  removed: Schema.Boolean,
  state: Schema.Literals(['idle', 'pending', 'running', 'waiting', 'awaiting_background', 'unknown']),
  source: Schema.Literals(['metadata', 'persisted', 'demo']),
  freshness: Schema.Literals(['synced', 'unavailable', 'illustrative']),
  activitySource: Schema.optional(Schema.Literals(['lazy', 'collector'])),
  activityNotice: Schema.optional(Schema.String),
  repoFullName: Schema.NullOr(Schema.String),
  branchName: Schema.NullOr(Schema.String),
  stage: Schema.Literals(['planning', 'ready', 'building', 'refine', 'merged', 'closed', 'unclassified']),
  stageReason: Schema.String,
  pullRequests: Schema.Array(PullRequestSchema),
  primaryPrUrl: Schema.optional(Schema.NullOr(Schema.String)),
  primaryPrBaseRef: Schema.optional(Schema.NullOr(Schema.String)),
  primaryPrDefaultBranch: Schema.optional(Schema.NullOr(Schema.String)),
  hasNonDefaultPrTarget: Schema.optional(Schema.Boolean),
  hasCodeRabbitReview: Schema.optional(Schema.Boolean),
  hasBackgroundTask: Schema.optional(Schema.Boolean),
  backgroundTaskSources: Schema.optional(Schema.Array(BackgroundTaskSourceSchema)),
  latestHistoryAt: Schema.optional(Schema.NullOr(Schema.String)),
  recencyState: Schema.optional(Schema.Literals(['available', 'pending'])),
  recencyChecked: Schema.optional(Schema.Boolean),
  recencyActivityEventId: Schema.optional(Schema.Number),
  recencyCheckedMessageAt: Schema.optional(Schema.NullOr(Schema.Number)),
  lastMessageAt: Schema.optional(Schema.NullOr(Schema.Number)),
  latestTurn: Schema.NullOr(TurnSchema),
  activeTurns: Schema.Array(TurnSchema),
  activeTurnCount: Schema.optional(Schema.Natural),
  activeTurnsTruncated: Schema.optional(Schema.Boolean),
  activeTurnsRevision: Schema.optional(Schema.String),
  lastActivityEventId: Schema.optional(Schema.Number),
  lastEvidenceGeneration: Schema.NullOr(Schema.Number),
  lastMetadataGeneration: Schema.NullOr(Schema.Number),
  lastObservedAt: Schema.NullOr(Schema.Number),
  lastEventId: Schema.Number
});
const SourceHealthFields = {
  connectivity: Schema.optional(Schema.Literals(['online', 'offline', 'connecting'])),
  sourceFreshness: Schema.optional(Schema.Literals(['current', 'unknown', 'stale'])),
  state: Schema.String,
  generation: Schema.Number,
  lastError: Schema.NullOr(Schema.String),
  lastReceivedAt: Schema.NullOr(Schema.String)
};
const ProviderHealthSchema = Schema.Struct({...SourceHealthFields, providerInstance: Schema.String});
export const CollectorSchema = Schema.Struct({
  providerInstance: Schema.optional(Schema.String),
  aggregateState: Schema.optional(Schema.Literals(['healthy', 'connecting', 'degraded', 'offline'])),
  ...SourceHealthFields,
  sources: Schema.optional(Schema.Array(ProviderHealthSchema))
});
export const InterfaceStateSchema = Schema.Struct({
  density: Schema.Literals(['overview', 'compact', 'balanced', 'roomy', 'comfortable']),
  presentation: Schema.Literals(['panorama', 'matrix', 'list'])
});
export type InterfaceState = typeof InterfaceStateSchema.Type;
export const TaskStatusSchema = Schema.Literals(['blocked', 'prioritized']);
export type TaskStatus = typeof TaskStatusSchema.Type;
export const TaskAnnotationSchema = Schema.Struct({
  status: Schema.NullOr(TaskStatusSchema),
  note: Schema.String,
  updatedAt: Schema.String,
  revision: Schema.optional(CursorSchema)
});
export type TaskAnnotation = typeof TaskAnnotationSchema.Type;
export const TaskAnnotationsSchema = Schema.Record(Schema.String, TaskAnnotationSchema);
export type TaskAnnotations = typeof TaskAnnotationsSchema.Type;
export const SnapshotSchema = Schema.Struct({
  version: Schema.Literal(1),
  workspaceId: Schema.String,
  workspaceSlug: Schema.optional(Schema.String),
  interfaceState: Schema.optional(InterfaceStateSchema),
  taskAnnotations: Schema.optional(TaskAnnotationsSchema),
  taskAnnotationRevision: Schema.optional(CursorSchema),
  cursor: CursorSchema,
  collector: CollectorSchema,
  sessions: Schema.Array(SessionSchema)
});
export type Session = typeof SessionSchema.Type;
export type Snapshot = typeof SnapshotSchema.Type;
export type Collector = typeof CollectorSchema.Type;
