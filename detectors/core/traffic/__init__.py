"""The per-pool traffic check (A5, A12, C4) and server-to-pool inference (C2).

Pure functions: replies in, plain JSON-ready dicts out. No network, no files.

The traffic check ADAPTS and reports; it stops a pool's EPP rules only when
it cannot tell which EPP serves the pool (C4, Nov 20):

    ok           one EPP carries >= min_share of the pool's EPP traffic and it is
                 the one expected (previous run, else cluster.yaml's active EPP)
    adapted      one EPP carries >= min_share but it is not the expected one:
                 use it, and report "active EPP changed from X to Y"
    mixed        several EPPs of the pool share its traffic, none >= min_share:
                 use all of them that carry traffic
    unknown      no EPP traffic for the pool, an input is missing, or an EPP with
                 traffic in the pool's namespace reports no pool. EPP rules STOP.
    setup_error  cluster.yaml contradicts the replies (e.g. the declared active
                 EPP reports another pool). EPP rules STOP.

The measured set (a block's `epps`) is every EPP of the pool with traffic
above 0, in every mode (backlog item 3): a request is a request, and missing
is never zero. The min_share rule only names the main router: `primary_epp`
(the top EPP when it carries min_share or more, else None; `primary_epps`
with one per InferencePool) and, in `one` mode, the status above. A reason
line names the other EPPs measured ("also measured: b (4.1%)"). The next
run expects the EPPs that served by the rule, not every EPP measured.

The pool's `epp_mode` (cluster.yaml) says how its routers serve:

    one            one router serves, the rest are spare (the default): the
                   statuses above
    failover       several routers, one serving at a time (judged by the
                   router check); the statuses above for now
    active-active  every active router may serve at once: no min_share
                   rule, the declared active EPPs are expected. `ok` when
                   every EPP with traffic is declared active; `adapted` when
                   another one carried traffic; never `mixed`.
                   `router_changes: {joined, left}`: EPPs with traffic not
                   declared active, and declared active EPPs with none.

Every block carries `mode`, so readers need not load cluster.yaml again.

Shares are computed WITHIN the pool's own EPPs (never cluster-wide). One pool's
result never changes another's. With one pool declared and today's data, the
check is today's sum: the active EPP against every EPP of the pool, limit 90%.

An EPP is identified by (namespace, app_kubernetes_io_name). EPPs in some
namespaces carry no app_kubernetes_io_name; they are keyed (namespace, "") and
shown as `namespace/<InferencePool>`.

Such an EPP can still be told apart (C4: infer, report, the owner confirms).
Every series a scrape target gives carries its scrape `job`, and the pool's
ready-servers gauge (EPP_POOL_FALLBACK_QUERY, every label kept) shows which
job reports the pool's InferencePool. When exactly one job does, that job
names the EPP: its questions are scoped by `job="..."` instead of the app
label (the block's "epp_match"), and its name is the declared EPP that the
job or its pods' names match (else the job's own name, to confirm). It is
"inferred, not confirmed" until cluster.yaml says it (an EPP's
`match: {label, value}`). The pool's EPP rules stop only when this cannot
be told: no job seen, or several jobs share the pool's one traffic number.
A pool whose EPPs carry the app label is checked exactly as before.

A pool may declare several InferencePools (`inference_pool: [a, b]`; owner,
2026-12-02): with prefill and decode behind two routers, each router reports
its own InferencePool and sees every request. Each one's router is the
pool's own (never `other_inference_pools`), and the share is judged within
each InferencePool's own EPPs (`_by_inference_pool`). A pool with one
InferencePool is checked exactly as before.

All of the above is the "legacy" form: a day that recorded TRAFFIC_QUERY is
checked exactly this way, forever. A day that recorded POD_TRAFFIC_QUERY is
checked in the "pods" form (check_traffic(form="pods"), router facts Step
0): routers are told apart by their pods, InferencePools are placed by
checkable rules with a frozen per-day carry, and a pool's EPP rules stop
only when there is no router data. See the section "The pods form" below.

The code is split by job; every name is still read as traffic.<name>:

    questions.py   the question texts, reading the answers, the EPP rows
    check.py       the traffic check (check_traffic)
    placement.py   router identity, InferencePool placement, the carry
    servers.py     the pod checks and which servers belong to which pool
    endpoints.py   each EPP's endpoint list and the pools built from it
"""
from __future__ import annotations

from detectors.core.traffic.questions import (CARRIED_RULES, CARRY_FILE, CARRY_SCHEMA,
                                              DEFAULT_MIN_SHARE, DEFAULT_SERVER_LABEL,
                                              DISCOVERY_SCHEMA, ENDPOINTS_LABEL, ENDPOINTS_QUERY,
                                              EPP_LABEL, EPP_POOL_FALLBACK_QUERY, EPP_POOL_QUERY,
                                              FORMS, GATEWAY_LABEL, IDENTITY_LABEL, MODEL_LABEL,
                                              PLACEMENT_RULES, PODS_CHECK, POD_TRAFFIC_KEY,
                                              POD_TRAFFIC_LABEL, POD_TRAFFIC_QUERY,
                                              POOL_NAME_LABEL, QUESTION_LABELS, RULE_SOURCE,
                                              SCOPE_BY_ENDPOINTS, SERVERS_BY_LABEL_QUERY,
                                              SERVERS_SCHEMA, STATUSES, STOP_KINDS, TOOL_QUESTIONS,
                                              TRAFFIC_CLUSTER_SCHEMA, TRAFFIC_QUERY,
                                              TRAFFIC_SCHEMA, _DEPLOYMENT_POD, _STATEFULSET_POD,
                                              EppKey, Source, Unavailable, _ask_saved, _check_form,
                                              _deployment_of, _fmt, _pct, _previous,
                                              all_traffic_texts, name_epp, parse_epp_identities,
                                              parse_epp_pools, parse_epp_traffic, question_label,
                                              read_rows, recorded_form, recorded_sources,
                                              recorded_text, tool_questions, traffic_questions)
from detectors.core.traffic.placement import (_POD_KINDS, RouterKey, _display_names, _ip_facts,
                                              _plus, _pod_routers, _ready_check,
                                              _routers_and_names, _seed_carry, _served_check,
                                              carry_from_previous, carry_of, day_carry,
                                              day_routers, empty_carry, parse_pod_ips,
                                              parse_pod_traffic, place_inference_pools,
                                              read_traffic_result, result_block, router_identity,
                                              saved_discovery)
from detectors.core.traffic.endpoints import (ENDPOINTS_LIVE, ENDPOINTS_NOT_RECORDED,
                                              ENDPOINTS_SCHEMA, ENDPOINT_LABEL, ENDPOINT_SHAPES,
                                              POD_SHAPES, _IPV4, _IPV6, _K8S_NAME, _RANK,
                                              _SHAPE_MANY, _SHAPE_ONE, _k8s_name,
                                              _servers_from_lists, _shape_words, endpoint_pod,
                                              endpoint_report, endpoint_servers_by_ip,
                                              endpoint_shape, endpoints_question,
                                              parse_endpoint_lists, provisional_pools)
from detectors.core.traffic.servers import (_check_pods, _stop, _unrouted_namespaces,
                                            infer_servers, pool_block, server_label_for,
                                            servers_for)
from detectors.core.traffic.check import (_active_active, _also_measured, _by_inference_pool,
                                          _rename, _shares, _tell_unlabelled, check_traffic,
                                          stopped_pools)
