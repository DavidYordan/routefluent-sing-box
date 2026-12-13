#!/usr/bin/env python3
"""Build RF's controlled sing-box binary.

Upstream sing-box 1.13.16 and later owns AnyTLS ``client_metadata``.  The
RF patch is therefore limited to the provider-scoped DNS resolver
group, request-scoped HTTPS DoH failures, the Device/LineAsset ingress-binding transport, and strict
``sing-box check`` pre-start validation, plus root-only observation of the
business process's loaded input.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import time


SING_BOX_REPO = "https://github.com/SagerNet/sing-box.git"
SING_ANYTLS_REPO = "https://github.com/anytls/sing-anytls.git"
SING_BOX_VERSION = "v1.14.2"
SING_ANYTLS_VERSION = "v0.0.11"
SING_BOX_COMMIT = "af6e64c3b69e6132ebaee0e1a3d24e93903f6709"
SING_ANYTLS_COMMIT = "130d2e61b8895727bfed4942c535e91b246a9603"
REPO_ROOT = Path(__file__).resolve().parent
PATCH_ID = "rf-doh-message-scope-v1"
FEATURE_UPSTREAM_ANYTLS_CLIENT_METADATA = "upstream_anytls_client_metadata"
FEATURE_RF_DNS_RESOLVER_GROUP = "rf_dns_resolver_group"
FEATURE_RF_INGRESS_BINDING = "rf_ingress_binding"
FEATURE_RF_DNS_CHECK_START_VALIDATION = "rf_dns_check_start_validation"
FEATURE_RF_NATIVE_CURRENT = "rf_native_current_root_observation"
FEATURE_RF_ROUTE_CONNECTIONS = "rf_native_route_connections"
FEATURE_RF_ACTIVITY = "rf_native_business_activity"
FEATURE_RF_CONNECT_RESULTS = "rf_native_socks5_connect_results"
FEATURE_RF_DOH_REQUEST_SCOPE = "rf_doh_request_scope"
PATCHED_SING_BOX_VERSION = "1.14.2-rf-dns.22"
DEFAULT_TAGS = "with_utls with_clash_api"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run(args: list[str], cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    cwd_display = str(cwd) if cwd else os.getcwd()
    print(f"+ {cwd_display}> {' '.join(args)}")
    completed = subprocess.run(
        args,
        cwd=str(cwd) if cwd else None,
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    if completed.stdout:
        print(completed.stdout, end="")
    if completed.returncode != 0:
        raise RuntimeError(f"command failed with exit {completed.returncode}: {' '.join(args)}")
    return completed.stdout


def require_tool(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"{name} executable not found in PATH")
    return found


def read_git_config(git: str, repository: Path, key: str) -> str:
    completed = subprocess.run(
        [git, "config", "--local", "--get", key],
        cwd=str(repository),
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    if completed.returncode == 1:
        return ""
    if completed.returncode != 0:
        raise RuntimeError(f"unable to read Git config {key} in {repository}: {completed.stdout.strip()}")
    return completed.stdout.strip()


def remove_tree(path: Path) -> None:
    def handle_remove_error(func, target, exc_info):
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except Exception:
            raise exc_info[1]

    shutil.rmtree(path, onerror=handle_remove_error)


def clone_exact(repo: str, tag: str, expected_commit: str, dest: Path) -> Path:
    git = require_tool("git")
    if dest.exists():
        git_marker = dest / ".git"
        if git_marker.exists():
            autocrlf = read_git_config(git, dest, "core.autocrlf").lower()
            if autocrlf != "false":
                print(f"[WARN] local source cache {dest} does not guarantee LF checkout; refreshing")
            else:
                actual = run([git, "rev-parse", "HEAD"], cwd=dest).strip()
                if actual == expected_commit:
                    print(f"[INFO] reuse local source cache: {dest}")
                    run([git, "reset", "--hard", expected_commit], cwd=dest)
                    run([git, "clean", "-fdx"], cwd=dest)
                    return dest
                print(f"[WARN] local source cache {dest} is {actual}, expected {expected_commit}; refreshing")
        else:
            print(f"[WARN] local source cache path is not a git checkout: {dest}; refreshing")

    last_err: Exception | None = None
    for attempt in range(1, 4):
        if dest.exists():
            remove_tree(dest)
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            run([git, "-c", "core.autocrlf=false", "clone", "--depth", "1", "--branch", tag, repo, str(dest)])
            run([git, "config", "--local", "core.autocrlf", "false"], cwd=dest)
            last_err = None
            break
        except RuntimeError as exc:
            last_err = exc
            if attempt == 3:
                break
            print(f"[WARN] clone attempt {attempt}/3 failed for {repo}; retrying")
            time.sleep(3 * attempt)
    if last_err is not None:
        raise last_err
    dest.parent.mkdir(parents=True, exist_ok=True)
    actual = run([git, "rev-parse", "HEAD"], cwd=dest).strip()
    if actual != expected_commit:
        raise RuntimeError(
            f"{repo} {tag} resolved to {actual}, expected {expected_commit}; refusing to build unknown source"
        )
    return dest


def replace_once(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    if old not in text:
        raise RuntimeError(f"patch anchor not found in {path}: {old!r}")
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def copy_patch_file(source_dir: Path, relative_path: str) -> None:
    source = REPO_ROOT / "patches" / "sing-box" / relative_path
    if not source.is_file():
        raise RuntimeError(f"patch source file not found: {source}")
    target = source_dir / relative_path
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)


def gofmt_files(paths: list[Path]) -> None:
    gofmt = require_tool("gofmt")
    run([gofmt, "-w", *[str(path) for path in paths]])


def patch_sing_box(source_dir: Path) -> None:
    # Each native TLS config retains its own volatile tickets. Clones keep
    # that config's cache; independent trust/credential configs never share it.
    replace_once(
        source_dir / "common/tls/std_client.go",
        "\tvar tlsConfig tls.Config\n",
        "\tvar tlsConfig tls.Config\n\ttlsConfig.ClientSessionCache = tls.NewLRUClientSessionCache(0)\n",
    )
    copy_patch_file(source_dir, "common/tls/rf_client_session_test.go")
    replace_once(
        source_dir / "common/tls/utls_client.go",
        "\tvar tlsConfig utls.Config\n",
        "\tvar tlsConfig utls.Config\n\tif options.Reality == nil || !options.Reality.Enabled {\n\t\ttlsConfig.ClientSessionCache = utls.NewLRUClientSessionCache(0)\n\t}\n",
    )
    copy_patch_file(source_dir, "common/tls/rf_utls_session_test.go")
    # Passive compiler-owned connection references travel with the actual
    # loaded bytes. Native routing never consumes or qualifies them.
    replace_once(
        source_dir / "option/options.go",
        "type _Options struct {\n",
        "type _Options struct {\n\tRFRouteConnections json.RawMessage `json:\"rf_route_connections,omitempty\"`\n",
    )
    replace_once(
        source_dir / "common/trafficcontrol/manager.go",
        "type Manager struct {\n",
        "type Manager struct {\n\trfTrafficEpochID string\n\trfTrafficEpochError error\n\trfTrafficStartedAt time.Time\n\trfClosedTraffic map[string]RFActivityTotal\n",
    )
    replace_once(
        source_dir / "common/trafficcontrol/manager.go",
        "func NewManager(outbound adapter.OutboundManager) *Manager {\n\treturn &Manager{\n",
        "func NewManager(outbound adapter.OutboundManager) *Manager {\n\tepoch, epochErr := uuid.NewV4()\n\treturn &Manager{\n\t\trfTrafficEpochID: epoch.String(),\n\t\trfTrafficEpochError: epochErr,\n\t\trfTrafficStartedAt: time.Now().UTC(),\n",
    )
    replace_once(
        source_dir / "common/trafficcontrol/manager.go",
        "\t\tm.closedUploadTotal += evicted.Upload.Load()\n\t\tm.closedDownloadTotal += evicted.Download.Load()\n",
        "\t\tupload, download := evicted.Upload.Load(), evicted.Download.Load()\n\t\tm.closedUploadTotal += upload\n\t\tm.closedDownloadTotal += download\n\t\tm.rfRetireTraffic(&evicted, upload, download)\n",
    )
    replace_once(
        source_dir / "common/trafficcontrol/manager.go",
        "\t\tm.closedUploadTotal += element.Value.Upload.Load()\n\t\tm.closedDownloadTotal += element.Value.Download.Load()\n",
        "\t\tupload, download := element.Value.Upload.Load(), element.Value.Download.Load()\n\t\tm.closedUploadTotal += upload\n\t\tm.closedDownloadTotal += download\n\t\tmetadata := element.Value\n\t\tm.rfRetireTraffic(&metadata, upload, download)\n",
    )
    copy_patch_file(source_dir, "common/trafficcontrol/rf_epoch.go")
    copy_patch_file(source_dir, "common/trafficcontrol/rf_activity.go")
    copy_patch_file(source_dir, "common/trafficcontrol/rf_activity_test.go")
    copy_patch_file(source_dir, "common/trafficcontrol/rf_selection.go")
    copy_patch_file(source_dir, "common/rfconnection/connect.go")
    copy_patch_file(source_dir, "protocol/socks/rf_connect_test.go")
    copy_patch_file(source_dir, "protocol/group/rf_selection_test.go")
    replace_once(
        source_dir / "common/trafficcontrol/tracker.go",
        "type TrackerMetadata struct {\n",
        "type TrackerMetadata struct {\n\trfSelection *rfSelection\n",
    )
    replace_once(
        source_dir / "common/trafficcontrol/tracker.go",
        "\treturn TrackerMetadata{\n",
        "\treturn TrackerMetadata{\n\t\trfSelection: &rfSelection{upload: upload, download: download},\n",
    )
    replace_once(
        source_dir / "protocol/group/selector.go",
        '\t"github.com/sagernet/sing-box/common/interrupt"\n',
        '\t"github.com/sagernet/sing-box/common/interrupt"\n\t"github.com/sagernet/sing-box/common/trafficcontrol"\n',
    )
    replace_once(
        source_dir / "protocol/group/selector.go",
        "\tconn, err := s.selected.Load().DialContext(ctx, network, destination)\n",
        "\tselected := s.selected.Load()\n\tctx = rfconnection.WithConnectSelection(ctx, s.Tag(), selected.Tag())\n\tconn, err := selected.DialContext(ctx, network, destination)\n",
    )
    replace_once(
        source_dir / "protocol/group/selector.go",
        '\t"github.com/sagernet/sing-box/common/interrupt"\n',
        '\t"github.com/sagernet/sing-box/common/interrupt"\n\t"github.com/sagernet/sing-box/common/rfconnection"\n',
    )
    replace_once(source_dir / "protocol/socks/outbound.go", '"github.com/sagernet/sing-box/common/dialer"', '"github.com/sagernet/sing-box/common/dialer"\n\t"github.com/sagernet/sing-box/common/rfconnection"')
    replace_once(source_dir / "protocol/socks/outbound.go", "type Outbound struct {\n", "type Outbound struct {\n\trfSOCKS5 bool\n")
    replace_once(source_dir / "protocol/socks/outbound.go", "\t\tresolve:   version == socks.Version4,\n", "\t\tresolve:   version == socks.Version4,\n\t\trfSOCKS5: version == socks.Version5,\n")
    replace_once(source_dir / "protocol/socks/outbound.go", "func (h *Outbound) DialContext(ctx context.Context, network string, destination M.Socksaddr) (net.Conn, error) {\n", "func (h *Outbound) DialContext(ctx context.Context, network string, destination M.Socksaddr) (result net.Conn, resultErr error) {\n\tif h.rfSOCKS5 && N.NetworkName(network) == N.NetworkTCP {\n\t\tif finish := rfconnection.StartSOCKS5Connect(ctx, h.Tag()); finish != nil {\n\t\t\tdefer func() { finish(resultErr) }()\n\t\t}\n\t}\n")
    replace_once(
        source_dir / "protocol/group/selector.go",
        "\treturn s.interruptGroup.NewConn(conn, interrupt.IsExternalConnectionFromContext(ctx)), nil\n",
        "\treturn s.interruptGroup.NewConn(trafficcontrol.RFSelectedConnection(ctx, conn, s.Tag(), selected.Tag()), interrupt.IsExternalConnectionFromContext(ctx)), nil\n",
    )
    replace_once(
        source_dir / "protocol/group/selector.go",
        "\tconn, err := s.selected.Load().ListenPacket(ctx, destination)\n",
        "\tselected := s.selected.Load()\n\tconn, err := selected.ListenPacket(ctx, destination)\n",
    )
    replace_once(
        source_dir / "protocol/group/selector.go",
        "\treturn s.interruptGroup.NewPacketConn(conn, interrupt.IsExternalConnectionFromContext(ctx)), nil\n",
        "\treturn s.interruptGroup.NewPacketConn(trafficcontrol.RFSelectedPacketConnection(ctx, conn, s.Tag(), selected.Tag()), interrupt.IsExternalConnectionFromContext(ctx)), nil\n",
    )
    for handler in ("ConnectionHandler", "PacketConnectionHandler"):
        replace_once(
            source_dir / "protocol/group/selector.go",
            f"\tif outboundHandler, isHandler := selected.(adapter.{handler}); isHandler {{\n",
            f"\tif outboundHandler, isHandler := selected.(adapter.{handler}); isHandler {{\n\t\ttrafficcontrol.RFRecordSelectedHandler(conn, s.Tag(), selected.Tag())\n",
        )
    replace_once(
        source_dir / "route/conn.go",
        '\t"github.com/sagernet/sing-box/common/tlsspoof"\n',
        '\t"github.com/sagernet/sing-box/common/tlsspoof"\n\t"github.com/sagernet/sing-box/common/trafficcontrol"\n',
    )
    for anchor in (
        "\terr = N.ReportConnHandshakeSuccess(conn, remoteConn)\n",
        "\t\tremotePacketConn = bufio.NewUnbindPacketConn(remoteConn)\n",
        "\terr = N.ReportPacketConnHandshakeSuccess(conn, remotePacketConn)\n",
    ):
        indent = "\t\t" if anchor.startswith("\t\t") else "\t"
        remote = "remotePacketConn" if "ReportPacket" in anchor else "remoteConn"
        replace_once(source_dir / "route/conn.go", anchor, indent + f"trafficcontrol.RFBindSelectedConnection(conn, {remote})\n" + anchor)
    replace_once(
        source_dir / "experimental/clashapi/connections.go",
        "\t\tif r.Header.Get(\"Upgrade\") != \"websocket\" {\n",
        "\t\tepoch, err := trafficManager.RFTrafficEpoch()\n"
        "\t\tif err != nil {\n\t\t\thttp.Error(w, err.Error(), http.StatusInternalServerError)\n\t\t\treturn\n\t\t}\n"
        "\t\tw.Header().Set(\"X-Rf-Traffic-Epoch\", epoch)\n"
        "\t\tif r.Header.Get(\"Upgrade\") != \"websocket\" {\n",
    )
    replace_once(
        source_dir / "cmd" / "sing-box" / "cmd_run.go",
        "\t\truntimeDebug.FreeOSMemory()\n",
        "\t\tcloseRFCurrentObserve := startRFCurrentObserve(options.RawMessage, instance.RFConnectionsSnapshot, instance.RFActivitySnapshot, instance.RFConnectResultsSnapshot, instance.RFEntryDialSnapshot)\n\t\truntimeDebug.FreeOSMemory()\n",
    )
    replace_once(
        source_dir / "cmd" / "sing-box" / "cmd_run.go",
        "\t\t\tcancel()\n\t\t\tcloseCtx, closed := context.WithCancel(context.Background())\n",
        "\t\t\tcloseRFCurrentObserve()\n\t\t\tcancel()\n\t\t\tcloseCtx, closed := context.WithCancel(context.Background())\n",
    )
    copy_patch_file(source_dir, "cmd/sing-box/rf_current_linux.go")
    copy_patch_file(source_dir, "cmd/sing-box/rf_current_other.go")
    replace_once(
        source_dir / "cmd/sing-box/cmd_run.go",
        "\tctx, cancel := context.WithCancel(service.ExtendContext(globalCtx))\n",
        "\tctx, cancel := context.WithCancel(service.ExtendContext(globalCtx))\n\tctx = rfCurrentContext(ctx)\n",
    )
    replace_once(
        source_dir / "common/dialer/default.go",
        '\t"github.com/sagernet/sing-box/common/listener"\n',
        '\t"github.com/sagernet/sing-box/common/listener"\n\t"github.com/sagernet/sing-box/common/rfconnection"\n',
    )
    replace_once(source_dir / "common/dialer/default.go", "type DefaultDialer struct {\n", "type DefaultDialer struct {\n\trfConnections *rfconnection.Observer\n")
    replace_once(source_dir / "common/dialer/default.go", "\treturn &DefaultDialer{\n", "\treturn &DefaultDialer{\n\t\trfConnections: service.FromContext[*rfconnection.Observer](ctx),\n")
    replace_once(
        source_dir / "common/dialer/default.go",
        "\tif d.networkStrategy == nil {\n\t\tconn, err := listener.ListenNetworkNamespace[net.Conn]",
        "\tif d.networkStrategy == nil {\n\t\trfStarted := time.Now()\n\t\tconn, err := listener.ListenNetworkNamespace[net.Conn]",
    )
    replace_once(
        source_dir / "common/dialer/default.go",
        "\tvar dialer net.Dialer\n\tif N.NetworkName(network) == N.NetworkTCP {\n",
        "\trfStarted := time.Now()\n\tvar dialer net.Dialer\n\tif N.NetworkName(network) == N.NetworkTCP {\n",
    )
    replace_once(source_dir / "common/dialer/default.go", "return d.trackConn(ctx, address, conn, err)", "return d.trackConn(ctx, address, conn, err, rfStarted)")
    replace_once(source_dir / "common/dialer/default.go", "return d.trackConn(ctx, address, conn, nil)", "return d.trackConn(ctx, address, conn, nil, rfStarted)")
    replace_once(source_dir / "common/dialer/detour.go", '"github.com/sagernet/sing-box/adapter"', '"github.com/sagernet/sing-box/adapter"\n\t"github.com/sagernet/sing-box/common/rfconnection"')
    replace_once(
        source_dir / "common/dialer/detour.go",
        "\treturn dialer.DialContext(ctx, network, destination)\n",
        "\treturn dialer.DialContext(rfconnection.WithDetourDial(ctx, d.detour, destination), network, destination)\n",
    )
    replace_once(source_dir / "protocol/anytls/outbound.go", '"github.com/sagernet/sing-box/common/dialer"', '"github.com/sagernet/sing-box/common/dialer"\n\t"github.com/sagernet/sing-box/common/rfconnection"')
    replace_once(source_dir / "protocol/anytls/outbound.go", '\t"os"\n', '\t"os"\n\t"time"\n')
    replace_once(
        source_dir / "protocol/anytls/outbound.go",
        "\th.rewriteClientMetadata(conn)\n\terr = M.SocksaddrSerializer.WriteAddrPort(conn, destination)\n",
        "\th.rewriteClientMetadata(conn)\n"
        "\tif stream, ok := conn.(interface{ SetRFOpenReport(func(bool, time.Time)) }); ok {\n"
        "\t\tif report := rfconnection.DetourDialReport(ctx, h.Tag(), destination); report != nil {\n"
        "\t\t\tstream.SetRFOpenReport(report)\n\t\t}\n\t}\n"
        "\terr = M.SocksaddrSerializer.WriteAddrPort(conn, destination)\n",
    )
    replace_once(
        source_dir / "common/dialer/default.go",
        "func (d *DefaultDialer) trackConn(ctx context.Context, destination M.Socksaddr, conn net.Conn, err error) (net.Conn, error) {\n",
        "func (d *DefaultDialer) trackConn(ctx context.Context, destination M.Socksaddr, conn net.Conn, err error, rfStarted time.Time) (net.Conn, error) {\n\tif d.rfConnections != nil {\n\t\td.rfConnections.ObserveEntryDial(ctx, rfStarted, conn, err)\n\t}\n",
    )
    replace_once(
        source_dir / "common/dialer/default.go",
        "\t\t\treturn nil, err\n\t\t}\n\t}\n\tif !fastFallback && !isPrimary {\n",
        "\t\t\treturn d.trackConn(ctx, address, nil, err, rfStarted)\n\t\t}\n\t}\n\tif !fastFallback && !isPrimary {\n",
    )
    replace_once(
        source_dir / "common/dialer/default.go",
        "\tif d.connectionManager != nil {\n\t\tconn = d.connectionManager.TrackConn(conn)\n",
        "\tif d.rfConnections != nil {\n\t\tconn = d.rfConnections.Track(ctx, conn)\n\t}\n\tif d.connectionManager != nil {\n\t\tconn = d.connectionManager.TrackConn(conn)\n",
    )
    copy_patch_file(source_dir, "common/rfconnection/connections.go")
    copy_patch_file(source_dir, "common/rfconnection/entry_dial.go")
    copy_patch_file(source_dir, "common/rfconnection/connections_test.go")
    copy_patch_file(source_dir, "rf_connections.go")
    replace_once(
        source_dir / "cmd" / "sing-box" / "cmd_check.go",
        "\tif err == nil {\n\t\tinstance.Close()\n\t}\n\tcancel()\n\treturn err\n",
        "\tif err != nil {\n\t\tcancel()\n\t\treturn err\n\t}\n\terr = instance.PreStart()\n\tif err != nil {\n\t\tcancel()\n\t\treturn err\n\t}\n\terr = instance.Close()\n\tcancel()\n\treturn err\n",
    )
    replace_once(
        source_dir / "constant" / "dns.go",
        '\tDNSTypeTailscale   = "tailscale"\n',
        '\tDNSTypeTailscale                 = "tailscale"\n'
        '\tDNSTypeRFResolverGroup  = "rf_resolver_group"\n'
        '\tDNSTypeRFIngressBinding = "rf_ingress_binding"\n',
    )
    replace_once(
        source_dir / "option" / "dns.go",
        "type DHCPDNSServerOptions struct {\n\tLocalDNSServerOptions\n\tInterface string `json:\"interface,omitempty\"`\n}\n",
        "type DHCPDNSServerOptions struct {\n\tLocalDNSServerOptions\n\tInterface string `json:\"interface,omitempty\"`\n}\n\n"
        "type RFResolverGroupDNSServerOptions struct {\n"
        "\tPrimary                  []string           `json:\"primary,omitempty\"`\n"
        "}\n\n"
        "type RFIngressBindingDNSServerOptions struct {\n"
        "\tBindingFile   string `json:\"binding_file\"`\n"
        "\tLogicalDomain string `json:\"logical_domain\"`\n"
        "\tQueryName     string `json:\"query_name,omitempty\"`\n"
        "\tResolver      string `json:\"resolver\"`\n"
        "}\n",
    )
    replace_once(
        source_dir / "include" / "registry.go",
        '\t"github.com/sagernet/sing-box/dns/transport/local"\n',
        '\t"github.com/sagernet/sing-box/dns/transport/local"\n'
        '\t"github.com/sagernet/sing-box/dns/transport/rfbinding"\n'
        '\t"github.com/sagernet/sing-box/dns/transport/rfgroup"\n',
    )
    replace_once(
        source_dir / "include" / "registry.go",
        "\tlocal.RegisterTransport(registry)\n",
        "\tlocal.RegisterTransport(registry)\n"
        "\trfbinding.RegisterTransport(registry)\n"
        "\trfgroup.RegisterTransport(registry)\n",
    )
    copy_patch_file(source_dir, "dns/transport/rfgroup/rfgroup.go")
    copy_patch_file(source_dir, "dns/transport/rf_https_request_test.go")
    copy_patch_file(source_dir, "dns/transport/rf_https_http1_test.go")
    copy_patch_file(source_dir, "dns/transport/rf_https_size_test.go")
    copy_patch_file(source_dir, "dns/transport/rf_https_lifetime.go")
    # One DoH request owns its stream. A deadline does not prove that the
    # shared HTTP transport or concurrent queries need recovery/reset.
    https_transport = source_dir / "dns/transport/https.go"
    # RFC 8484 section 6 bounds this first untrusted DNS wire message, not
    # the shared transport. Preserve full valid messages and sibling streams.
    replace_once(
        https_transport,
        'const MimeType = "application/dns-message"\n',
        'const MimeType = "application/dns-message"\n\n// RFC 8484 section 6.\nconst rfHTTPSMaximumDNSMessage = 65535\n',
    )
    replace_once(
        https_transport,
        """\tvar responseMessage mDNS.Msg
\tif response.ContentLength > 0 {
\t\tresponseBuffer := buf.NewSize(int(response.ContentLength))
\t\tdefer responseBuffer.Release()
\t\t_, err = responseBuffer.ReadFullFrom(response.Body, int(response.ContentLength))
\t\tif err != nil {
\t\t\treturn nil, err
\t\t}
\t\terr = responseMessage.Unpack(responseBuffer.Bytes())
\t} else {
\t\trawMessage, err = io.ReadAll(response.Body)
\t\tif err != nil {
\t\t\treturn nil, err
\t\t}
\t\terr = responseMessage.Unpack(rawMessage)
\t}
""",
        """\tif response.ContentLength > rfHTTPSMaximumDNSMessage {
\t\treturn nil, E.New("DoH message exceeds 65535-byte wire limit")
\t}
\trawMessage, err = io.ReadAll(io.LimitReader(response.Body, rfHTTPSMaximumDNSMessage+1))
\tif err != nil {
\t\treturn nil, err
\t}
\tif len(rawMessage) > rfHTTPSMaximumDNSMessage {
\t\treturn nil, E.New("DoH message exceeds 65535-byte wire limit")
\t}
\tvar responseMessage mDNS.Msg
\terr = responseMessage.Unpack(rawMessage)
""",
    )
    replace_once(https_transport, '\t"errors"\n', "")
    replace_once(https_transport, '\t"time"\n', "")
    replace_once(https_transport, "\ttransportResetAt time.Time\n", "")
    replace_once(https_transport, "\tt.transportResetAt = time.Now()\n", "")
    replace_once(
        https_transport,
        """func (t *HTTPSTransport) Exchange(ctx context.Context, message *mDNS.Msg) (*mDNS.Msg, error) {
	startAt := time.Now()
	response, err := t.exchange(ctx, message)
	if err != nil {
		if errors.Is(err, context.DeadlineExceeded) {
			t.transportAccess.Lock()
			defer t.transportAccess.Unlock()
			if t.transportResetAt.After(startAt) {
				return nil, err
			}
			t.resetTransportLocked()
		}
		return nil, err
	}
	return response, nil
}
""",
        """func (t *HTTPSTransport) Exchange(ctx context.Context, message *mDNS.Msg) (*mDNS.Msg, error) {
	return t.exchange(ctx, message)
}
""",
    )
    replace_once(
        https_transport,
        """func (t *HTTPSTransport) Close() error {
	t.Reset()
	return nil
}
""",
        """func (t *HTTPSTransport) Close() error {
	t.transportAccess.Lock()
	current := t.transport
	t.transport = nil
	t.transportAccess.Unlock()
	if current != nil {
		current.Close()
	}
	return nil
}
""",
    )
    replace_once(
        https_transport,
        "\tdefer t.transportAccess.Unlock()\n\tt.resetTransportLocked()\n",
        "\tdefer t.transportAccess.Unlock()\n\tif t.transport != nil {\n\t\tt.resetTransportLocked()\n\t}\n",
    )
    replace_once(
        https_transport,
        "\tcurrentTransport := t.transport\n\tt.transportAccess.Unlock()\n",
        "\tcurrentTransport := t.transport\n\tt.transportAccess.Unlock()\n\tif currentTransport == nil {\n\t\treturn nil, net.ErrClosed\n\t}\n",
    )
    wrapper = source_dir / "dns/transport/https_transport.go"
    replace_once(
        wrapper,
        "func (h *HTTPSTransportWrapper) RoundTrip(request *http.Request) (*http.Response, error) {\n",
        "func (h *HTTPSTransportWrapper) RoundTrip(request *http.Request) (*http.Response, error) {\n"
        "\trequest = request.WithContext(context.WithValue(request.Context(), httpsDialOwnerKey{}, request.Context()))\n",
    )
    replace_once(wrapper, "\tclosed         bool\n", "\tclosed         bool\n\tdialCancels    map[*context.CancelFunc]struct{}\n")
    replace_once(wrapper, "\t\tconnections: make(map[*httpsTrackedConn]struct{}),\n", "\t\tconnections: make(map[*httpsTrackedConn]struct{}),\n\t\tdialCancels: make(map[*context.CancelFunc]struct{}),\n")
    replace_once(
        wrapper,
        """		DialTLSContext: func(ctx context.Context, _, _ string, _ *tls.STDConfig) (net.Conn, error) {
			resultConn, err := dialer.DialContext(ctx, N.NetworkTCP, serverAddr)
			if err != nil {
				return nil, err
			}
			if tlsConn, isTLSConn := resultConn.(tls.Conn); isTLSConn {
				state := tlsConn.ConnectionState()
				if state.NegotiatedProtocol != http2.NextProtoTLS {
					tlsConn.Close()
					fallback.Store(true)
					return nil, errFallback
				}
			}
			return wrapper.trackConn(resultConn)
		},
""",
        """		DialTLSContext: func(ctx context.Context, _, _ string, _ *tls.STDConfig) (net.Conn, error) {
			return wrapper.dial(ctx, dialer, serverAddr, true)
		},
""",
    )
    for signature in (
        "DialContext: func(ctx context.Context, _, addr string)",
        "DialTLSContext: func(ctx context.Context, _, _ string)",
    ):
        replace_once(
            wrapper,
            f"\t\t{signature} (net.Conn, error) {{\n"
            "\t\t\tresultConn, err := dialer.DialContext(ctx, N.NetworkTCP, serverAddr)\n"
            "\t\t\tif err != nil {\n\t\t\t\treturn nil, err\n\t\t\t}\n"
            "\t\t\treturn wrapper.trackConn(resultConn)\n\t\t},\n",
            f"\t\t{signature} (net.Conn, error) {{\n"
            "\t\t\treturn wrapper.dial(ctx, dialer, serverAddr, false)\n\t\t},\n",
        )
    replace_once(
        wrapper,
        "\th.connections = nil\n\th.connAccess.Unlock()\n",
        "\tdials := make([]context.CancelFunc, 0, len(h.dialCancels))\n"
        "\tfor cancel := range h.dialCancels {\n\t\tdials = append(dials, *cancel)\n\t}\n"
        "\th.connections = nil\n\th.dialCancels = nil\n\th.connAccess.Unlock()\n"
        "\tfor _, cancel := range dials {\n\t\tcancel()\n\t}\n",
    )
    copy_patch_file(source_dir, "dns/transport/rfgroup/rfgroup_test.go")
    copy_patch_file(source_dir, "dns/transport/rfgroup/request_scope_test.go")
    copy_patch_file(source_dir, "dns/transport/rfbinding/rfbinding.go")
    copy_patch_file(source_dir, "dns/transport/rfbinding/rfbinding_test.go")


def verify_sing_anytls_dependency(sing_box_dir: Path, sing_anytls_dir: Path) -> None:
    go_mod = (sing_box_dir / "go.mod").read_text(encoding="utf-8")
    expected_requirement = f"github.com/anytls/sing-anytls {SING_ANYTLS_VERSION}"
    if expected_requirement not in go_mod:
        raise RuntimeError(
            f"sing-box {SING_BOX_VERSION} does not require the controlled dependency {expected_requirement}"
        )
    actual = run([require_tool("git"), "rev-parse", "HEAD"], cwd=sing_anytls_dir).strip()
    if actual != SING_ANYTLS_COMMIT:
        raise RuntimeError(
            f"sing-anytls {SING_ANYTLS_VERSION} resolved to {actual}, expected {SING_ANYTLS_COMMIT}"
        )


def patch_sing_anytls(sing_anytls_dir: Path) -> None:
    stream = sing_anytls_dir / "session/stream.go"
    replace_once(stream, '\t"sync"\n', '\t"sync"\n\t"sync/atomic"\n')
    replace_once(stream, "\treportOnce sync.Once\n", "\treportOnce sync.Once\n\trfOpenReport atomic.Pointer[func(bool, time.Time)]\n")
    replace_once(
        stream,
        "// Read implements net.Conn\n",
        "func (s *Stream) SetRFOpenReport(report func(bool, time.Time)) {\n\ts.rfOpenReport.Store(&report)\n}\n\n"
        "func (s *Stream) rfReportOpen(accepted bool) {\n"
        "\tif report := s.rfOpenReport.Swap(nil); report != nil {\n\t\t(*report)(accepted, time.Now())\n\t}\n}\n\n"
        "// Read implements net.Conn\n",
    )
    for signature in ("func (s *Stream) closeLocally() {\n", "func (s *Stream) closeWithError(err error) error {\n"):
        replace_once(stream, signature, signature + "\ts.rfOpenReport.Store(nil)\n")

    session = sing_anytls_dir / "session/session.go"
    replace_once(
        session,
        "\t\t\t\ts.synDoneLock.Unlock()\n\t\t\t\tif hdr.Length() > 0 {\n",
        "\t\t\t\ts.synDoneLock.Unlock()\n"
        "\t\t\t\ts.streamLock.RLock()\n\t\t\t\tstream := s.streams[sid]\n\t\t\t\ts.streamLock.RUnlock()\n"
        "\t\t\t\tif hdr.Length() == 0 && stream != nil {\n\t\t\t\t\tstream.rfReportOpen(true)\n\t\t\t\t}\n"
        "\t\t\t\tif hdr.Length() > 0 {\n",
    )
    replace_once(
        session,
        "\t\t\t\t\t// report error\n\t\t\t\t\ts.streamLock.RLock()\n\t\t\t\t\tstream, ok := s.streams[sid]\n\t\t\t\t\ts.streamLock.RUnlock()\n\t\t\t\t\tif ok {\n",
        "\t\t\t\t\tif stream != nil {\n\t\t\t\t\t\tstream.rfReportOpen(false)\n",
    )


def build(args: argparse.Namespace) -> None:
    workdir = Path(args.workdir).resolve()
    src_root = workdir / "src"
    sing_box_dir = src_root / f"sing-box-{SING_BOX_VERSION.removeprefix('v')}"
    sing_anytls_dir = src_root / f"sing-anytls-{SING_ANYTLS_VERSION.removeprefix('v')}"

    clone_exact(SING_BOX_REPO, SING_BOX_VERSION, SING_BOX_COMMIT, sing_box_dir)
    clone_exact(SING_ANYTLS_REPO, SING_ANYTLS_VERSION, SING_ANYTLS_COMMIT, sing_anytls_dir)
    verify_sing_anytls_dependency(sing_box_dir, sing_anytls_dir)
    patch_sing_box(sing_box_dir)
    patch_sing_anytls(sing_anytls_dir)

    go = require_tool("go")
    run([go, "mod", "edit", f"-replace=github.com/anytls/sing-anytls={sing_anytls_dir}"], cwd=sing_box_dir)
    gofmt_files([
        sing_anytls_dir / "session" / "stream.go",
        sing_anytls_dir / "session" / "session.go",
        sing_box_dir / "common" / "dialer" / "default.go",
        sing_box_dir / "common" / "dialer" / "detour.go",
        sing_box_dir / "protocol" / "anytls" / "outbound.go",
        sing_box_dir / "common" / "rfconnection" / "entry_dial.go",
        sing_box_dir / "common" / "tls" / "std_client.go",
        sing_box_dir / "common" / "tls" / "utls_client.go",
        sing_box_dir / "common" / "tls" / "rf_client_session_test.go",
        sing_box_dir / "common" / "tls" / "rf_utls_session_test.go",
        sing_box_dir / "common" / "trafficcontrol" / "rf_activity.go",
        sing_box_dir / "common" / "trafficcontrol" / "rf_activity_test.go",
        sing_box_dir / "common" / "trafficcontrol" / "rf_selection.go",
        sing_box_dir / "common" / "trafficcontrol" / "tracker.go",
        sing_box_dir / "protocol" / "group" / "selector.go",
        sing_box_dir / "protocol" / "group" / "rf_selection_test.go",
        sing_box_dir / "route" / "conn.go",
        sing_box_dir / "rf_connections.go",
        sing_box_dir / "cmd" / "sing-box" / "rf_current_linux.go",
        sing_box_dir / "cmd" / "sing-box" / "rf_current_other.go",
        sing_box_dir / "option" / "options.go",
        sing_box_dir / "cmd" / "sing-box" / "cmd_check.go",
        sing_box_dir / "constant" / "dns.go",
        sing_box_dir / "dns" / "transport" / "https.go",
        sing_box_dir / "dns" / "transport" / "https_transport.go",
        sing_box_dir / "dns" / "transport" / "rf_https_lifetime.go",
        sing_box_dir / "dns" / "transport" / "rf_https_request_test.go",
        sing_box_dir / "dns" / "transport" / "rf_https_http1_test.go",
        sing_box_dir / "dns" / "transport" / "rf_https_size_test.go",
        sing_box_dir / "dns" / "transport" / "rfbinding" / "rfbinding.go",
        sing_box_dir / "dns" / "transport" / "rfbinding" / "rfbinding_test.go",
        sing_box_dir / "dns" / "transport" / "rfgroup" / "rfgroup.go",
        sing_box_dir / "dns" / "transport" / "rfgroup" / "rfgroup_test.go",
        sing_box_dir / "dns" / "transport" / "rfgroup" / "request_scope_test.go",
        sing_box_dir / "include" / "registry.go",
        sing_box_dir / "option" / "dns.go",
    ])

    output = Path(args.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update({"GOOS": args.goos, "GOARCH": args.goarch, "CGO_ENABLED": "0"})

    tags = " ".join(args.tags.split())
    build_cmd = [
        go,
        "build",
        "-trimpath",
        "-ldflags",
        f"-s -w -X github.com/sagernet/sing-box/constant.Version={PATCHED_SING_BOX_VERSION}",
    ]
    if tags:
        build_cmd.extend(["-tags", tags])
    build_cmd.extend(["-o", str(output), "./cmd/sing-box"])
    run(build_cmd, cwd=sing_box_dir, env=env)

    metadata = {
        "schema": "rf.sing_box_build.v1",
        "name": "sing-box",
        "patch_id": PATCH_ID,
        "features": [
            FEATURE_RF_NATIVE_CURRENT,
            "rf_native_entry_dials",
            "rf_native_anytls_detour_dials",
            FEATURE_RF_ROUTE_CONNECTIONS,
            FEATURE_RF_ACTIVITY,
            FEATURE_RF_CONNECT_RESULTS,
            FEATURE_RF_DOH_REQUEST_SCOPE,
            FEATURE_UPSTREAM_ANYTLS_CLIENT_METADATA,
            FEATURE_RF_DNS_RESOLVER_GROUP,
            FEATURE_RF_INGRESS_BINDING,
            FEATURE_RF_DNS_CHECK_START_VALIDATION,
        ],
        "sing_box_version": SING_BOX_VERSION,
        "sing_box_commit": SING_BOX_COMMIT,
        "sing_anytls_version": SING_ANYTLS_VERSION,
        "sing_anytls_commit": SING_ANYTLS_COMMIT,
        "version_name": PATCHED_SING_BOX_VERSION,
        "goos": args.goos,
        "goarch": args.goarch,
        "cgo_enabled": "0",
        "tags": tags.split() if tags else [],
        "source_repositories": {
            "sing_box": SING_BOX_REPO,
            "sing_anytls": SING_ANYTLS_REPO,
        },
        "binary": str(output),
        "binary_size": output.stat().st_size,
        "binary_sha256": sha256_file(output),
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    manifest = Path(args.manifest).resolve()
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True))


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build RF sing-box with the controlled DNS resolver patch.")
    default_workdir = Path(__file__).resolve().parent / "work"
    default_output = Path(__file__).resolve().parent / "dist" / "sing-box-linux-amd64"
    default_manifest = Path(__file__).resolve().parent / "dist" / "sing-box-linux-amd64.rf-dns.json"
    parser.add_argument("--workdir", default=str(default_workdir))
    parser.add_argument("--output", default=str(default_output))
    parser.add_argument("--manifest", default=str(default_manifest))
    parser.add_argument("--goos", default="linux")
    parser.add_argument("--goarch", default="amd64")
    parser.add_argument("--tags", default=os.environ.get("RF_SING_BOX_TAGS", DEFAULT_TAGS))
    return parser.parse_args(argv)


if __name__ == "__main__":
    try:
        build(parse_args(sys.argv[1:]))
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
