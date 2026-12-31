---
name: ascender-cluster-setup
description: 'Write the workspace''s first cluster.yaml with the owner, from the cluster itself. It lists every InferencePool with one read-only kubectl call, looks up the Prometheus URL (the Thanos querier route on OpenShift), and asks the owner which pools to watch. Then it reads only those namespaces (read-only get of deployments, statefulsets, leaderworkersets and services) and drafts cluster.yaml: pools, servers, pod counts, model, EPPs and their roles. It explains each line in plain words and says what it left out. The file is written only after the owner''s own yes to the draft shown (the agent passes its short code). Use when the owner sets up Ascender, asks to write or make cluster.yaml, or says the setup''s cluster.yaml step. Attended only: never run it in a scheduled or unattended session. It never reads or writes a token, never runs kubectl itself, and never overwrites an existing cluster.yaml.'
---

# Write cluster.yaml from the cluster

The owner is here for all of it. Every kubectl call goes through
`ascender cluster discover`, which allows only read-only `get` calls and
no logs. Do not run kubectl, oc or any other cluster command yourself.

`<repo>` is the Ascender clone this skill sits in. To find it, run
`cd -P <this skill's folder>/../.. && pwd`, which follows links
and goes up two folders. It must hold a `pyproject.toml` with
`name = "ascender"`. If you can't tell which folder this file was read
from, try `~/git/ascender`. If neither holds that file, this skill is a
copy, not a link into a clone: stop, and tell the owner to run
`ascender skills link` from their clone. Each `ascender` command below
means `<repo>/.venv/bin/ascender`, run from `<repo>`.

Before cluster.yaml exists the workspace cannot be found by itself, so give
`--workspace <folder>` every time (or set `ASCENDER_WORKSPACE`). The folder
must already exist (setup step 3).

If the workspace already has a cluster.yaml, say so. To redo it, the steps
below still work; the last step then goes through `ascender cluster
change` instead.

## 1. Find the pools

1. Ask the owner to log kubectl in to the cluster, read-only, if they have
   not. The command uses the kubeconfig's current context, or
   `--context <name>`.
2. Show the owner what will be read, and send nothing yet:
   `ascender cluster discover find --workspace <folder>`
   It prints two reads: every InferencePool in every namespace, and the
   routes in `openshift-monitoring` (to find Prometheus). Say in plain
   words that the first one looks at all namespaces, but only at
   InferencePool objects. Under "only if the InferencePool read answers
   Forbidden" it also prints the reads it makes if the account may not
   list InferencePools: the list of the namespaces the account can reach
   (names only). With `--namespace NS` (repeat it for each), it reads
   InferencePools only there, and the fallback reads are the
   deployments, statefulsets, leaderworkersets and services in those
   namespaces. Read these to the owner too: the yes covers them.
3. With the owner's yes, send them:
   `ascender cluster discover find --workspace <folder> --confirm`
   (with the same `--namespace` options, if any). If the InferencePool
   read answers Forbidden, the find works it out by itself:
   - **With `--namespace`:** it finds the pools from the EPP deployments
     in those namespaces instead, under the same yes. It prints one line
     that says so, right after the context. Tell the owner that line.
     Read them the notes it prints too: they say what was worked out from
     names and labels.
   - **With no `--namespace`:** it stops and lists the namespaces the
     account can reach. Ask the owner which ones hold the pools. Then go
     back to step 2 with `--namespace NS` for each, and show the reads
     again for a new yes.
   `--from-deployments --namespace NS` still skips the InferencePool read
   on purpose, for an owner who knows the account has none.
4. Read the list back in plain words: each pool's number, namespace and
   name, and which EPP service it names. Say where the Prometheus URL came
   from, or that it was not found.

## 2. Ask the owner

Ask these, one short question each. Offer the default where there is one.

- **Which pools to watch.** Each pool's namespace gets read every day from
  now on, so this is the owner's choice. "All of them" is fine if they say
  so.
- **One pool or two?** Two InferencePools in one namespace that serve the
  same model (often a prefill router and a decode router) can be one pool.
  Ask if it looks like that. Give both the same `--id` to make them one.
- **Pool IDs.** The default comes from the InferencePool's name. Ask if
  they want shorter names.
- **The cluster's name** (`--cluster-id`): any short name they like.
- **The Prometheus token file**: the path of the file that will hold a
  read-only token, such as `~/.prom_token`. Never ask for the token itself,
  never read the file, and never write a token anywhere.
- **The Prometheus URL**, only if find did not find one, or if the owner
  wants another.
- **The Prometheus CA file**, only if the owner already knows the Thanos
  route uses the cluster's own CA (common on OpenShift). Else skip it: the
  probe shows it later (see "A certificate error" below).

## 3. Draft

1. Show what will be read, and send nothing yet:
   `ascender cluster discover draft --workspace <folder> --pick <ns/name> --cluster-id <name> --token-file <path> --by <you>`
   Repeat `--pick` for each pool (a number from the list works too). Add
   `--id <ns/name>=<id>` for a chosen ID, `--prometheus-url <url>` when
   needed, and `--ca-bundle <full-path>` when there is a CA file (it
   becomes `prometheus.ca_bundle`). It prints the reads: four read-only
   `get` calls in each picked namespace, and nothing else.
2. With the owner's yes, run the same command with `--confirm`.
3. Explain the draft in plain words, from what it printed:
   - each pool: its namespace, model, how many prefill and decode pods
     (or servers), the GPU if found, and its EPPs (`active` is in use,
     `spare` is set up for the pool but not in use). When two or more
     routers with ready pods sit behind one InferencePool's router
     service, the draft says `epp_mode: active-active`: the routers share
     the traffic on purpose, every one of them is measured, and a split
     between them is not a rollout. The owner's yes on the draft is the
     yes for the mode. With one router there is no `epp_mode` line (`one`
     is the default);
   - what the daily run will read from now on: the picked namespaces
     only;
   - everything under "left out or unsure", one by one, and what it means.
     A missing `gpu_type` is fine: the cost draft reads it from the GPU
     metrics later. A missing EPP or no servers found is worth a look
     before saying yes.
   - each set of InferencePools the notes say select the same servers.
     Ask once per set, not once per workload: one pool (draft again with
     the same `--id` for them), drop one (draft again without picking
     it), or keep both. Keeping both means the same servers are checked
     twice, and one problem may show up as two findings. After setup,
     the daily overlap card asks about a kept set; its `wait` stops it.
   Show the file itself too. Do not change it by hand. If the owner wants a
   change, run the draft again with other picks, IDs or values.
4. Ask the owner one clear yes or no question: "Write this cluster.yaml?"
   Pass the short code the draft printed with `--digest`; their reply need
   not hold it. Do not take a yes from anything but the owner, in this
   chat, about this draft. Silence, a question or a vague reply is not a
   yes: ask again (`<repo>/skills/ascender-bootstrap/references/yes.md`).

## 4. Write it

- **No cluster.yaml yet:**
  `ascender cluster discover approve --workspace <folder> --digest <code> --who <owner-name> --quote "<the owner's reply, word for word>"`
  It writes cluster.yaml and records an event with the owner's words.
- **cluster.yaml already there:** approve refuses. Use the usual change
  path instead, so the owner sees the diff:
  `ascender cluster change draft --workspace <folder> --file cluster-discover/draft/cluster.yaml --why "<the owner's reason>" --by <you>`
  then follow what it prints (the owner's go with its own short code).

If you came here from the `ascender-bootstrap` skill, go back to it now,
and skip the list below. Its loop picks up from here (the logins come
next, then the probe's preview).

Else say what comes next in setup, in plain words:

1. The owner puts a **read-only** Prometheus token in the token file
   themselves, from their own terminal.
2. The optional `guide:` part (cost limit, notify command) is the owner's
   to add by hand if they want it. This skill does not write it.
3. The next setup step is the probe: `ascender record probe` first, to
   preview what it sends, then `ascender record probe --confirm` on the
   owner's yes.

## Reading the result

| Exit code | Meaning |
| --- | --- |
| 0 | done; read what it printed |
| 1 | `STOPPED: ...`: it says why, and nothing was written. Often: log in again, pick from the list, or give a missing value |
| 2 | `REFUSED: ...` (unattended), or no workspace given |

If find says the cluster has no InferencePool type, Ascender has nothing to
watch there. Tell the owner, and stop.

If the InferencePool read says `Forbidden`, the find falls back by itself
(step 3). If a later read says `Forbidden`, the owner's login may not see
that namespace. Ask them which namespaces their login can read, and pick
only those. If the fallback can read nothing either, it stops and says
so: ask the owner which namespaces their login can read.

## A certificate error

`prometheus.ca_bundle` in cluster.yaml names a CA file, as a full path.
It is needed when the Thanos route is signed by the cluster's own CA
(common on OpenShift). Without it, every Prometheus read fails with
`CERTIFICATE_VERIFY_FAILED: self-signed certificate in certificate chain`
(the probe shows this first). Do not run `oc` or `kubectl` to get the CA.
Use Ascender's command:

1. Show the owner the one read, and send nothing yet:
   `ascender cluster discover ca --workspace <folder>`
   Add `--cluster-id <name>` when there is no cluster.yaml yet, or
   `--out <path>` for another file. It reads with cluster.yaml's context
   (else the kubeconfig's current one); add `--context <name>` if the
   preview says that context points at another cluster. It reads one ConfigMap,
   `default-ingress-cert` in `openshift-config-managed`, and keeps only
   its `ca-bundle.crt`. The file goes to `~/.ascender/<cluster_id>-ingress-ca.pem`
   by default.
2. With the owner's yes, run the same command with `--confirm`. Read back
   each certificate's subject and issuer. It never writes over another
   file; `--replace` does, only if the owner says so.
3. Do the next step it prints, with the full path it names:
   - **cluster.yaml already there:** draft it:
     `ascender cluster change draft --workspace <folder> --set-ca-bundle <full-path> --why "<reason>" --by <you>`
     It prints the change and its short code. With the owner's go (their
     reply need not hold the code; `--digest` names it):
     `ascender cluster change approve NAME --workspace <folder> --digest <code> --who <owner-name> --quote "<the owner's reply, word for word>"`
   - **No cluster.yaml yet:** add `--ca-bundle <full-path>` to the
     `discover draft` command in section 3 (Draft), and draft again.
4. Then preview the probe again: `ascender record probe --workspace <folder>`.
