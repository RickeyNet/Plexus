# Shared UI building blocks

Read this before writing any component, hook or formatter in the frontend: the thing you need probably
exists in `src/components/` or `src/lib/` (paths below are under `netcontrol/static/frontend/src/`).
Reuse or extend it with a prop; never paste a second copy. Conventions and recipes: [overview.md](overview.md).
Full file list with one-line purposes: [../generated/frontend-files/](../generated/frontend-files/README.md). No `generated/` folder? Run `python tools/build_agent_index.py` first.

## Components (`components/`)

### Layout and page chrome
| Component | What / key props |
|---|---|
| `PageHeader` | The one page-title row (`.page-header` + `h2.page-title`). `title`, optional `summary` (muted line, new interface only), `children` = actions on the right |
| `PageHelp` | Dismissible help banner per page/tab. `pageKey`, `title`, `text`, `guide?` (`Page-Name#heading`), `variant: 'banner'\|'heading'` (heading for Settings tabs) |
| `GuideLink` | Link to a Help guide. `guide`, `children` (default "Read the guide"); `tests/test_help_docs.py` validates `guide` |
| `TabBar` | Page/section tab row. `tabs: {key,label,badge?,disabled?,title?}[]`, `active`, `onChange`, `size: 'md'\|'sm'` (sub-tabs), `trailing` (search/actions slot). State comes from `usePathTab` |
| `PathRedirect` | Route element of a retired path: `to`; replaces the location keeping the old link's query string and hash (`<Navigate to>` drops them) |
| `SegmentedControl` | Button group for a local view toggle. `options: {key,label,title?,disabled?}[]`, `value`, `onChange`, `size: 'sm'\|'xs'` |
| `Disclosure` | Collapsible block (body stays mounted). `title`, `badge?`, `summary?`, `defaultOpen` |
| `WidenToggle` | Widen a side panel to full width. `wide`, `onToggle`; pair with `useWideDetail` / `splitGridStyle` (`lib/wideDetail.ts`) |
| `UntestedBanner` | Non-dismissible "experimental" warning. `feature` |
| `Sidebar`, `TopBar` (new interface), `UserMenu`, `UpdateBanner`, `IdleTimeoutWatcher`, `TimeRangeBar` (+ `ClampedRangeHint {requested, shown}`), `StarfieldCanvas`, `PageLoader`, `ErrorBoundary` (`resetKey`) | App shell; mounted once by `App.tsx`. Only `ClampedRangeHint` is meant for pages |

### Data display and tables
| Component | What / key props |
|---|---|
| `DataTable` | `.data-table` inside `.table-scroll`. `compact`, `stickyHeader`, `maxHeight`, `children` = `<thead>/<tbody>` |
| `SortableTh` | Sortable `<th>` with `aria-sort`. `sortKey`, `sort`, `onSort` (from `useTableSort`) |
| `Pager` | Server-paged "1-20 of 340" + prev/next. `offset`, `pageSize`, `total`, `onChange(offset)`; pair with `useFilterOffset` |
| `ShowMoreButton` | "Show N more" for a list capped by `useShowMore`. `hiddenCount`, `onClick` |
| `DefinitionList` | Read-only label/value grid. `rows: [label, ReactNode][]`, `label?` |
| `Badge` | The one pill. `tone: success\|warning\|danger\|info\|neutral\|primary`, `size`, `solid`, `live` (pulsing dot), `onClick`/`pressed` (filter chip) |
| `SeverityBadge` / `StatusBadge` | Badge coloured by `severityTone` / `statusTone` (`kind: 'run'\|'compliance'`). `severity` / `status` |
| `StatTile` + `StatGrid` | KPI tile (`label`, `value`, `hint`, `tone`, `icon`, `compact`, `onClick`) in an auto-fit grid (`compact`, `minTileWidth`) |
| `SummaryStrip` | Compact counters above a list. `items: {label,value,hint?,tone?}[]` |
| `IssueList` | The rows of what is wrong right now (`Issue[]` from `pages/Dashboard/criticalIssues.ts`): the count and an action that scroll to an anchor or navigate, the first few items each a link to its detail (`IssueItem.to`), and a line saying why (`issueReason`). The Dashboard's Needs attention and Monitoring > Alerts' Right now |
| `ProgressBar` | Progress / share meter. `value` (0-100 or null), `tone`, `size`, `label` |
| `TagChips` / `TagChip` | Read-only tag chips. `tags`, `max` / `color`, `children` |
| `GitOwnedBadge` | "Git: source @ commit" pill. `record: GitOwnership` |
| `CopyButton` | Copy to clipboard with confirmation. `text: string \| () => string`, `label` |
| `ExportMenu` | "Export ▾" over formats. `items: {label, description?, href?, onClick?, download?, disabled?}[]` |
| `ExportTemplatesMenu` | Export menu from user export templates. `objectType`, `params?` |
| `Menu`, `KebabMenu`, `MenuItem` | Portal dropdown with keyboard nav. `Menu {trigger, label, align, width}`; `KebabMenu {label}` for row actions; `MenuItem {onSelect \| href, description?, download?}` |
| `ChangelogPanel`, `ChangelogTimeline`, `ChangeEntry`, `ChangeDiff` | Object change history. `ChangelogPanel` per object (`objectId` or `objectLabel`); `ChangelogTimeline {filter, pageSize, showObject}` |
| `ObjectDataPanel` | Tags, custom fields, computed fields and relationships of one object with edit. `objectType`, `objectId` |
| `InterfaceAddressesTable` | A device's interface IPs. `hostId`, `dense` |
| `FlaggedHostItem` | One `<li>` of a flagged-devices list: state badge, device link (`canOpen`), reason line and its link (Dashboard Site Health, Site map) |
| `DeviceLink` | The one link to a device page: text is the device's name (`name`, else `address`), `tab`, `children` for a button's text; no `hostId` renders plain text. Never hand-build `/devices/${id}` (`device-link` rule) |
| `CatalogueParts`: `CardHeader {title, sub, actions}`, `CatalogueBody {query, what, rows, empty}`, `RowActions {label, onEdit, onDelete, deleting}`, `Dash`, `DescriptionInput`, `SaveFailure {what, message}` | Building blocks of record catalogue pages (device model, VRFs, VLANs, intended config) |

### Feedback states
| Component | What / key props |
|---|---|
| `QueryError` | The failed-request state (danger Callout + Retry). `what`, `query` (or `error` + `onRetry`). Render on `isError && !data`, before loading |
| `LoadingState` | Spinner + text. `text` (default "Loading…"), `variant: 'block'\|'inline'`, `size` |
| `EmptyState` | `.empty-state`. `message`, `description`, `action` (CTA), `compact` (inside sections) |
| `Callout` | The one banner. `tone: info\|success\|warning\|danger`, `title`, `children`, `action`, `role` |
| `FieldError` | Inline field message (`.form-error`). `id`, `children`; set `aria-invalid` on the input |
| `SecretsMaskedNote` | Note above config text returned with `secrets_masked` |
| `BusyButton` | Async button: disabled + spinner + `aria-busy` while `busy`. `busy`, `busyLabel`, plus button attrs (`className="btn …"`) |

### Modals and dialogs
| Component | What / key props |
|---|---|
| `Modal` | The only modal primitive (portal, pinned header/footer, focus trap, Escape stack). `isOpen`, `onClose`, `title`, `size: small\|default\|medium\|large`, `footer`, `dismissible` |
| `ModalForm` | The body as a `<form>` so Enter submits. `id` (from `useId()`), `onSubmit()`, `disabled`; other buttons need `type="button"` |
| `ModalActions` | Cancel + primary footer. `onClose`, `primaryLabel`, `formId` or `onPrimary`, `primaryDisabled`, `primaryBusy`, `primaryBusyLabel`, `cancelLabel` ("Close" once part of the dialog's work is done and kept) |
| `useDialogs()` (`DialogProvider-context.ts`) | `await confirm({title, message, confirmLabel, cancelLabel?, confirmVariant?})` -> boolean; `await alert({title?, message, variant?})` or `alert('text')`. Provider mounted in `main.tsx` |
| `useConfirmDelete()` | Returns `(what, name, remove, note?) => Promise<boolean>`: confirm, delete, explain a 409 "in use" |
| `ConfirmDialog` / `AlertDialog` | Declarative versions (`isOpen`, `title`, `message`, `confirmLabel`, `loading`, `onConfirm`, `onCancel`); prefer `useDialogs` |
| `DeleteButton` | The delete button (`btn btn-danger`). `onClick`, `label`, `size: xs\|sm\|md`, `busy`; caller confirms |
| `JobStreamModal` | Live job log over WebSocket. `isOpen`, `onClose`, `title`, `wsPath`, `parseLine?`, `onComplete?(status)` |
| `ImportDialog` | Bulk CSV/YAML/JSON import with preview (Inventory, IPAM). `types`, `onClose` |
| `CredentialDeleteDialog` | Delete a credential after showing its usage. `credential`, `service?`, `onDelete`, `onDeleted?`, `onClose` |
| `MuteEntityModal` | Mute an integration entity or site (`target`), or several entities in one bulk request (`targets`). `onClose`, `onMuted?` |
| `ApprovalSection` | Four-eyes approval block (status, approver comment, approve/reject). `status`, `canApprove`, `onApprove`, `onReject`, `busyAction` … |
| `ChangePasswordModal`, `EditProfileModal` | Account dialogs (user menu / forced password change) |
| `useAddSource()` (`AddSourceProvider-context.ts`) | `{available, open}` for the app-wide Add source dialog |

### Forms and inputs
| Component | What / key props |
|---|---|
| `NameInput` + `useNameField` (`lib/useNameField.ts`) | Required unique name input with max length and "taken" error. `id`, `label`, `field`, `max`, `help` |
| `SecretInput` | Password field with Show/Hide. `id`, `label`, `value`, `onChange`, `invalid`, `describedBy` |
| `ValueSourceToggle`, `ExternalReferenceFields` (`ExternalReferenceFields.tsx`) | Stored value vs external secrets-provider reference (provider/path/key) |
| `CredentialSelect` | Credential for an SSH read (service first, then user's). `id`, `choice` (from `useCredentialChoice`), `serviceCredentialId`, `isAdmin` |
| `TenantSelect` | Tenant picker, hidden/read-only without the `organization` feature. `id`, `value`, `onChange`, `error` |
| `RecordKindSelect` | Picker for one DCIM record of `kind`. `id`, `kind`, `value`, `onChange`, `label`, `noneLabel` |
| `TagPicker` | Type-ahead tag chooser, can create. `value: number[]`, `onChange`, `canCreate`, `label`, `help` |
| `TagColorPicker` | Palette radio chips. `value`, `onChange`, `legend` |
| `CustomFieldInput` / `CustomFieldsForm` | One / all custom-field inputs for an `objectType`. `values`, `onChange`, `errors` |
| `CustomDataSection` | Tags + custom fields part of an object form, bound to `useCustomDataDraft`. `objectType`, `draft`, `canCreateTags` |
| `DynamicGroupFilterBuilder` | The criteria of a dynamic group filter (`lib/dynamicGroupFilter.ts` `FilterDraft`): inventory groups, tags and fields, platforms, status, name search, prefixes. `formId`, `draft`, `groups`, `onChange(patch)`. Used by the dynamic group editor and a design check's selection |
| `CustomDataFilter` | "Filter" menu over tags, custom fields and (with `deviceFacets`) device model facets. `objectType`, `value`, `onChange` |
| `CheckList` | Scrollable checkbox list with tri-state Select all. `label`, `items: {id,name,disabled?}[]`, `selected: Set`, `onChange` |
| `AccessGroupChecks` / `AccessRuleChecks` | Access-group checkboxes / a `{roles, groups}` permission rule. `value`, `onChange`, `accessGroups` |
| `DependsOnField` (+ `useDependsOnDraft`), `PolledByField` (+ `usePolledByDraft`), `PollIntervalField`, `MonitoringModeField` | Host/group monitoring form fields: parents, remote poller, poll interval override, monitoring mode |
| Settings kit (`pages/Settings/`): `SectionCard {title, description, actions}`, `SettingList`, `FormRow`, `TextField`, `SaveBar`, `AutoSaveNote` | Layout of a Settings tab; see `FRONTEND_STYLE.md` "Settings tabs" |

### Charts (`lib/echart.tsx`)
| Component | Key props |
|---|---|
| `TimeSeriesChart` | `series: {name, data: {time,value}[], color?, dashed?}[]`, `area`, `unit`, `yMin/yMax`, `height`, `annotations`, `threshold`, `valueFormatter`. Pass `time` as the backend gave it: the chart reads it as UTC (`chartTime` in `lib/chartLayout.ts`) and draws local time. The legend (two or more series) is on the top edge |
| `BarChart` | `categories`, `values`, `rotateLabels`, `height` |
| `GaugeChart` | `value`, `title`, `min`, `max` |
| `HeatmapChart` | `xLabels`, `yLabels`, `data: [x,y,v][]` |
| `useEChart(ref)` (`lib/useEChart.ts`) | Raw ECharts instance with resize handling for custom charts; colours via `lib/themeColors.ts` (`SERIES_COLORS`, `themeColorReader`) and number formats via `lib/chartFormat.ts` (`formatBpsValue`, `chartTooltipFormatter`) |

## Hooks (`lib/`)

| Hook | Signature / purpose |
|---|---|
| `usePathTab` | `(base, tabs, defaultTab, allowed?, nested?) => [tab, selectTab]`: tab in the URL path |
| `useShowMore` | `(items, step = 200) => { visible, hiddenCount, showMore }`; never auto-resets on refetch |
| `useTableSort` | `(rows, COMPARATORS, initial) => { rows, sort, toggle }`; comparators `compareText/compareNumber/compareDate/passRatio` |
| `usePendingKeys` | `<K>() => { isPending(key), anyPending, run(key, task) }`: per-row busy state |
| `useFilterOffset` | `(filter) => [offset, setOffset]`: resets to 0 when the filter changes (during render) |
| `useFilterOffsetParam` | `useFilterOffset` with the offset in a query parameter (`?offset=`), so Back returns to the same page; the page's filter setters also drop the parameter (`lib/useFilterOffset.ts`) |
| `useDebouncedValue` | `(value, delayMs = 250)`: for search boxes that query the server |
| `useFlashMessage` | `(timeoutMs = 8000) => { message, flash }`: short-lived result shown as a Callout |
| `useLinkedParam` / `useParamFilter` / `useDetailParam` | Query param that deep-links an open dialog (value + drop) / a URL-backed filter / a row detail's URL (`?probe=<id>`: open pushes, close drops) |
| `useJobSocket` | `(path \| null, handlers)`: `/ws/<path>` socket for job streams; `jobSocketUrl`, `parseSocketMessage` |
| `useBufferedLog` (`logBuffer.ts`) | Frame-batched, capped log lines for streaming output |
| `useCustomDataDraft` / `saveCustomDataDraft` | Draft of tags + custom fields for an object form |
| `useCredentialChoice`, `useDependsOnDraft`, `usePolledByDraft`, `useNameField` | Form drafts behind the matching fields above |
| `useObjectScope`, `useCanWriteGroup` (`objectScope.ts`) | Inventory-group write permission of the signed-in account |
| `useTimeRange` (`timeRange-context.ts`) | Global metric range: preset (`1h`…`365d`) or custom dates, kept in `?range=`; helpers `rangeQuery`, `clampPreset`, `toHours`, `toDays` in `timeRangeMap.ts` |
| `useWideDetail` (`wideDetail.ts`) | `[wide, toggle]` persisted; `splitGridStyle(wide)`, `DETAIL_STACK_STYLE`, `bringIntoView` |
| `useMediaQuery`, `useMountedRef`, `useScrollToHash`, `useSecondsSince`, `useThemeName` | Small utilities (media query, mounted flag, scroll to `#hash` when ready, live seconds counter, theme switch) |

## Utilities (`lib/`)

| Module | Exports to reuse |
|---|---|
| `datetime.ts` | `parseBackendDate` (naive backend times are UTC), `formatBackendDateTime` (to the minute), `formatBackendTimestamp`, `formatBackendDate`, `formatBackendTime`, `formatRelativeTime(value, now?)` ("45m ago", "in 2h 15m"), `toLocalInputValue`/`localInputToIso` (datetime-local inputs), `formatInterval(seconds)`, `formatClock` |
| `formatCount.ts` | `formatCount` (thousands separators, huge counts in E notation), `countLabel(n, one, many)`, `joinNames(names, max?)` ("A, B, C and 4 more") |
| `cve.ts` | `cveUrl(id)` (the CVE's cve.org record, `''` for anything else) |
| `severity.ts` | `Tone` type, `toneColor`, `severityTone`, `severityRank`, `normalizeSeverity`, `statusTone`, `complianceStatusTone`, `utilizationTone` |
| `tabGating.ts` | `visibleTabs(tabs, auth)`, `canUseFeature(f, auth)`, `canWriteFeature(f, auth)`, `resolveTab` |
| `tabPath.ts` | `resolvePathTab`, `pathForTab`, `tabFromPath` (pure) |
| `serviceMonitoringPaths.ts` | Detail URLs of Monitoring > Services: `servicePath`, `probePath`, `pathTestPath` (`?service=`, `?probe=`, `?path_test=`), `parseDetailId` |
| `endpointPaths.ts` | MAC Tracking URLs: an address's search (`endpointPath`: `?mac=`), a tab (`?view=`) |
| `tracePath.ts` | Topology map URLs: a trace (`tracePath`, `pathTestTrace`, `probeTrace`: `?trace_src=&trace_dst=&trace_traffic=`), a path test run (`runMapPath`: `?path_test=&path_run=`), a saved path (`savedPathPath`: `?saved_path=`); the link is `components/TracePathLink`. The user of a trace is never in its URL: a link hands it over as router state (`TraceLinkState`, `traceLinkUser`) |
| `devicePath.ts` | `devicePath(hostId, tab?)` (a device page path where a string is needed: `CountLink`, `navigate`), `DEVICE_TABS`, `DEVICE_ROUTE`, `deviceLabel` |
| `healthReason.ts` | `reasonLine(reason, {sources, now})` (the one line of a host health reason: what was measured, against what, since when, what raised it), `reasonLink(reason, hostId)`, `healthState`, `healthWindows`, `alertOriginKind`, `alertDetailLink`: every reason line goes through it (`agent-index/frontend/monitoring-ux.md`) |
| `clickable.ts` | `clickableProps(onActivate, opts?)`: keyboard-accessible clickable row/card |
| `serverFieldErrors.ts` | `serverFieldErrors(err)`, `pickFieldErrors(err, mapping)` |
| `recordSave.ts` | `runSave(save, nameField, setFailure, onClose, handle?)`: catalogue dialog save with 409 -> name taken |
| `selection.ts` | `chosenOrFirst(chosen, items)`: select default derived in render, not copied into state |
| `rowSelection.ts` | `useRowSelection(listedKeys)`: checkbox selection of a filtered table, narrowed in render to the rows listed (`selected`, `header` none/some/all, `toggle`, `toggleAll`, `clear`). Use it for a new selectable table |
| `numberInput.ts` | `parseBoundedInt`, `parseFiniteNumber` |
| `ipNetwork.ts` | `parseIpNetwork`, `networkContains`, `networksOverlap`, `compareIpText` |
| `json.ts` | `parseJsonArray`, `parseJsonObject` (never throw) |
| `csv.ts` | `toCsv(rows)` (RFC 4180, formula-safe text cells), `downloadText(filename, text, mime?)` (BOM for CSV) and `downloadBlob(filename, blob)` (a fetched or built file), `safeFileName(parts, ext)`, `safeFileStem(parts)` (also a zip entry name): every file a page saves from the browser goes through these (Topology JSON/SVG export, Reports export, AP Planner CSV and map export) |
| `zip.ts` | `buildZip(entries)`: a store-only zip (CRC-32, UTF-8 names), `crc32`, `ZipTooLargeError` past the non-Zip64 limits (AP Planner map export) |
| `pdf.ts` | `buildPdf(pages, {title})`: a PDF of JPEG pictures, one per page, long edge `PDF_LONG_EDGE_PT` (842 pt); `jpegInfo(bytes)` (AP Planner map export) |
| `floorImage.ts` | `pointToPct(clientX, clientY, rect)`, `clamp01`, `useFloorImageCacheKey(floorId, imageFilename)` (AP Planner; Floor Plans passes a plan's `image_filename` to `floorPlanImageUrl` instead): positions as 0..1 of a displayed floor image (Floor Plans pins, AP Planner); `loadImage(src)` (an image to draw on a canvas) |
| `extent.ts` | `maxOf`, `minOf` over iterables (no spread into `Math.max`) |
| `tree.ts` | `treeOrder`, `descendantIdsOf` for parent/child records |
| `themeColors.ts` | `themeColor`, `themeColorReader`, `resolveThemeVars`, `withAlpha`, `mixColors`, `subscribeThemeChange`, `SERIES_COLORS` |
| `chartFormat.ts` | `formatChartNumber`, `formatBpsTick`, `formatBpsValue`, `chartTooltipFormatter` |
| `pageLoaders.ts`, `lazyNamed.ts` | Route chunk loaders + `prefetchRoute`; `lazyNamed(() => import('./X'), 'X')` |
| `invalidateMetricQueries.ts` | `invalidateMetricQueries(qc)`: refresh every metric query after a poll |
| `pageVisibility.ts`, `userActivity.ts` | `pageHidden`, `onPageVisibilityChange`; `secondsSinceUserInput` (used by `apiRequest`) |
| `queryClient.ts` | `createAppQueryClient`, `clearSessionCaches`, `MUTATION_GC_MS` |
| Domain helpers | `customData.ts` (tag colours, object type labels), `pollInterval.ts`, `monitoringMode.ts`, `remotePollers.ts`, `objectChanges.ts`, `deviceModel.ts` (device facets/filters), `dynamicGroupFilter.ts`, `ipamModel.ts`, `networkObjects.ts`, `routing.ts`, `circuits.ts`, `dcim.ts`, `virtualization.ts`, `lifecycle.ts`, `hardware.ts`, `organization.ts`, `secretsProviders.ts`, `credentialChoice.ts`, `credentialUsage.ts`, `bulkImport.ts`, `sync.ts`, `chatops.ts`, `cloudProviderTerms.ts`, `deviceTypes.ts` (`DEVICE_TYPES`) |

## Before you write something new

- Grep `src/components`, `src/lib` and the page folder you are in; then check `src/api` for an existing hook.
- Page-local helpers used by a second page move to `lib/` (logic) or `components/` (UI), imported by both.
- Name clash: two different `TextField` components exist, `pages/Settings/FormFields.tsx` (Settings `FormRow` grid,
  `wide`, `error`) and `pages/Circuits/parts.tsx` (`max`, `multiline`, `error`); import the one whose props you need, by path.
