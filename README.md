# RF sing-box

RF 的受控制品构建仓库。它以固定的上游 sing-box 版本为基线，维护 RF 尚未被上游覆盖的 DNS 能力、普通TLS会话复用及业务进程的私有输入观察；AnyTLS 客户端元数据使用上游正式字段 `client_metadata`。

该仓库会：

1. 克隆并核对精确的上游 sing-box tag 与 commit；
2. 应用 RF DNS resolver group、LineAsset 入口 binding transport 与严格 `check` 生命周期补丁；
3. 构建静态 Linux amd64 二进制；
4. 输出可机读、带哈希的构建 manifest；
5. 通过 GitHub Actions 校验并发布不可变制品。

## 构建输入

| 输入 | 值 |
| --- | --- |
| sing-box | `v1.14.2` / `af6e64c3b69e6132ebaee0e1a3d24e93903f6709` |
| sing-anytls（上游依赖） | `v0.0.11` / `130d2e61b8895727bfed4942c535e91b246a9603` |
| RF patch id | `rf-doh-message-scope-v1` |
| 版本名 | `1.14.2-rf-dns.19` |
| 默认 build tags | `with_utls with_clash_api` |
| 目标 | `linux/amd64`, `CGO_ENABLED=0` |

## 能力边界

### DoH请求隔离

单个DoH查询的deadline只结束该请求及HTTP/2 stream，保留同一HTTPS连接上的其它查询及正常后续复用；不因一次超时重建共享transport，也不保存失败计数或上游健康资格。明确的native Reset替换活跃transport，关闭旧实例的连接及未完成拨号；Close则清空唯一current，结束所拥有的拨号和连接，后续查询返回`net.ErrClosed`，Reset也不能重新启用已关闭对象。真实TLS／HTTP/2消费者覆盖一个超时与健康并发查询、后续DNS回答及明确重置，HTTP/1.1／HTTP/2消费者另覆盖关闭时仍在进行的物理拨号。

HTTP/1.1的未完成物理拨号由原查询context持有；原查询取消或到期即结束该拨号，transport自身取消仍有效。查询元数据继续传给原生dialer，其它请求及健康连接各自保留自己的生命周期。真实HTTP transport覆盖取消与到期，TLS／HTTP/1.1消费者覆盖健康并发查询、原context元数据及其连接后续复用。

网络变化时，原生 DNS 路由器逐一重置已注册的传输。入口绑定和解析组沿用注册的传输，由持有连接的传输完成本次重置；同一个 DoH 传输可供多个绑定使用。

### 普通TLS会话复用

每份原生普通STD或uTLS配置持有自己实现的易失LRU会话缓存，其clone复用同一份缓存，独立配置分别持有信任及会话。缓存随配置和进程退出释放，不写票据文件、不跨配置或协议类型建立全局共享；TLS证书、SNI及代理协议原有验证继续由原生消费者处理。REALITY继续使用自身认证owner，不取得普通uTLS会话缓存。重复连接仍发送各自的代理认证，TLS复用不替代它。

uTLS只使用原指纹已经提供的票据／PSK扩展，不为恢复会话更换指纹、增加扩展或修改TLS版本。当前上游Chrome模板在TLS 1.2可使用票据，在TLS 1.3缺少PSK扩展时继续完整握手；缓存本身不承诺该分支的节省。真实TLS 1.2／1.3消费者验证STD恢复、Chrome支持范围、独立配置隔离、不可信证书拒绝及各次HTTP内容。

### 业务进程的已加载输入

Linux 的 `run --rf-observe-current` 在原生实例成功启动后，为自身 PID 开启 abstract Unix socket `@rf-business-current-<PID>`。仅 UID 0 的本地 peer 可读取 `GET /v1/current`，非 root 在 HTTP 解码前关闭；响应是该实例已加载的配置字节，附 `Content-Length`、`X-Rf-Native-Pid` 和 `X-Rf-Config-Sha256`。磁盘配置后来变化不改变返回值。重载先关闭旧观察入口，新实例成功启动后才公开新输入；停止关闭 listener 和连接，不写快照、凭据或 socket 文件。

这些字节可能含线路秘密，只供本机 root 消费；不得进入公开管理 API、日志或检测简报。绑定／服务失败只记录观察错误，不否决原生业务实例。批量及常驻完整路径检测的私有 worker 同样带该开关，供本机 Agent 按独有出站标签投影采样期间实际 TCP 对端；公开结果只含检测 PID／配置摘要／时间与对端，不带配置字节。普通控制加速器及其它临时 worker 不带该开关，不建立此入口。

同一入口的 `GET /v1/connections` 返回 `rf.native_connections.v1`，沿用相同 PID／配置 SHA 响应头。`connections` 每项保存 `outbound_tag`、`peer_ipv4`、`peer_port` 和 `count`：事实取自本实例成功拨号的实际 TCP socket，按出站标签与对端分组，多 IP 并列。DNS transport 不取得业务出站归属；经其它出站转发的上层跳不借用底层对端。

`GET /v1/entry-dials` 使用同一 root 入口，返回 `rf.native_entry_dials.v1`。各出站标签保留实际 IPv4 TCP 完成数、成功数和最后一次拨号的对端、时间及结果。观察在原生 socket 拨号处取得，跳过 DNS 拨号和调用方取消。两个快照之间的新事件可帮助检测进程定位路由入口故障。数据随该原生实例退役，原拨号、重试与转发行为由原消费者执行。

顶层可选 `rf_route_connections` 原样携带编译器为各末跳出站标签冻结的有序资产 `{id,fingerprint}` 引用。该字段是被动 JSON 输入，native 转发、拨号和启动不读取其内容或以其可用性取得资格；root 输入观察随实际加载字节公开它。本机 Agent 从同一快照投影已知引用，缺失或损坏只使对应身份未知并留下观察错误，不查后来中心目录补值，也不阻止完整代理路径采样。

计数只覆盖实例仍持有的 TCP 连接，不表示协议认证、应用成功、UDP 或全部线路健康。数据在内存随 socket 关闭释放，最后一份引用关闭即删除对应键；重载创建新的观察 owner，不保留历史、独立 TTL 或轮询任务。读取方须用同份已加载输入把出站映射到线路／入口；未能对应或多 IP 不能压成虚假唯一地址。观察不参与拨号选择、截止或继续服务资格。

### 整机流量计数

Clash `GET /connections` 的 `X-Rf-Traffic-Epoch` 与累计总量来自同一个原生 traffic manager。其 UUID 在 manager 创建时生成，同一实例的请求保持，原生重载（包括同 PID、同配置）生成新值；不使用 PID、配置摘要或时间间隔猜测计数连续性。生成失败只令这次可选观察返回错误，不拒绝原生业务启动。

同一root观察入口的`GET /v1/activity`返回`rf.native_activity.v1`：只包含本实例traffic manager的epoch及当前活跃流的ID、有序出站chain、upload／download累计值；不返回客户、目的地址、域名、规则或应用资料。PID／配置SHA仍来自该listener捕获的同一已加载实例；重载先关闭旧入口，新实例拥有新manager。关闭的流立即退出本投影，不读取原manager的关闭历史。Agent只以相同流／chain／epoch的连续计数形成路径传输增量，缺少基线仍为未知；传输字节不证明DNS、建连结果或应用成功。可选观察失败只拒绝本次读取，不改变业务服务。

该chain沿原生消费者实际采用的连接取得：selector只记录本次已持有的选择，TCP／UDP拨号结果随返回socket携带，connection manager消费实际获选socket后绑定到同一活跃流；handler直接分派则记录实际调用对象。拨号前traffic tracker的`Chain`和后来selector的`Now()`均不填补实际来源。未取得来源的流保留计数、chain为空，Agent将其计入不可归属；不补造路径成功，不影响转发。引用只随连接存在，不新增目的历史、轮询或持久状态；原缓冲／packet接口及可解包能力继续转交原生连接。没有启用原root观察入口的实例继续使用原socket，不为该观察包装连接。

同一root入口的`GET /v1/connect-results`返回`rf.native_connect_results.v1`，响应PID／配置SHA与当前实例保持同一来源，epoch复用本实例traffic manager。仅SOCKS5 TCP客户端的实际返回产生结果：成功返回已经消费远端CONNECT应答；失败保留原生错误，本端取消单独计数。selector在进入本次实际选中对象时捕获不可变来源，失败也不从后来选择补归属。没有原root观察上下文或属于DNS transport的调用不生成业务结果。

该实例只按已观察的配置选择／出站保留累计接受、失败和取消数，以及最近有效结果、最近失败与取消；取消不替换有效结果，成功不删除原失败。连接关闭不删除这些聚合，原实例退出即释放，新实例不继承；没有目的／终端键、逐流历史、额外拨号或轮询。原始错误只在root明细，本机Agent投影不复制目的和错误字符串；不同实际来源即使落到同一业务行／方案也分别保留。CONNECT应答不表示HTTP或客户应用成功，不改变原始转发、取消、期限或认证结果。

### 上游 AnyTLS `client_metadata`

sing-box 1.13.16 起原生支持 AnyTLS `client_metadata`。RF 编译器只生成这个上游字段：

```json
{
  "type": "anytls",
  "tag": "outbound-anytls",
  "server": "example.com",
  "server_port": 443,
  "password": "secret",
  "client_metadata": "mihomo/1.19.28"
}
```

旧私有字段 `client` 必须被 `sing-box check -c` 拒绝。设备是否具备该能力以受控二进制的版本证据判定，不再上报 RF 私有 AnyTLS capability。

### RF resolver group

补丁增加 `rf_resolver_group` DNS server，只组合当前策略明确声明的 DoH：

```json
{
  "tag": "rf-resolver-vendor-a",
  "type": "rf_resolver_group",
  "primary": ["vendor-a-doh"]
}
```

详细契约见 [docs/selected-resolver-policy.md](docs/selected-resolver-policy.md)。

- primary 必须引用原生 HTTPS 或 H3 DNS transport；
- transport error 只在本次请求中尝试下一个声明的 DoH，全部失败时保留各 resolver 的原始错误；
- 调用取消直接结束本次请求，SERVFAIL、NXDOMAIN 等有效 DNS 回答原样返回；
- 请求结果不累计健康资格、不启动后台探测、不改变 cache identity；
- 明确选择系统解析直接使用原生 `local` transport；
- 不提供 DoH 到系统解析的 fallback；退役字段由严格 decoder 拒绝；
- `sing-box check` 的 pre-start 检查 native 依赖与 transport 类型。

### RF LineAsset 入口 binding

`rf_ingress_binding` 是每个已部署域名 LineAsset 独立的 DNS-shaped transport。设备上的 transport 读取 Agent 原子提交的单一 binding current：`resolver` 按可选 `query_name`（缺省为 logical domain）委托给资产既定 resolver，并把答案归还给原 logical domain；`explicit_ipv4` 只为该资产的 logical domain 返回当前一个 IPv4。binding 按 Tenant／Device／LineAsset 与 logical domain 标识，`endpoint_family_id` 是可空的公共知识关联，不决定本机消费。Server 私有 worker 和明确的 resolver 对照不引用设备 binding 文件，存在别名配方时仍执行静态 query-name 改写。`binding_revision` 与 query name 进入 DNS cache environment；地址簿和历史候选不会进入 sing-box 配置，也不会形成 try-next。

## 本地构建与验证

依赖 Git、Go 1.25.5 和 Python 3.9+：

```bash
python build_rf_sing_box.py
```

输出：

```text
dist/sing-box-linux-amd64
dist/sing-box-linux-amd64.rf-dns.json
```

验证：

```bash
./dist/sing-box-linux-amd64 version
./dist/sing-box-linux-amd64 check -c testdata/anytls-client-metadata-check.json
! ./dist/sing-box-linux-amd64 check -c testdata/anytls-legacy-client-rejected.json
./dist/sing-box-linux-amd64 check -c testdata/rf-dns-resolver-group-check.json
./dist/sing-box-linux-amd64 check -c testdata/rf-dns-doh-bootstrap-check.json
./dist/sing-box-linux-amd64 check -c testdata/rf-ingress-binding-check.json
! ./dist/sing-box-linux-amd64 check -c testdata/rf-dns-invalid-primary-local.json
! ./dist/sing-box-linux-amd64 check -c testdata/rf-dns-invalid-fallback-https.json
! ./dist/sing-box-linux-amd64 check -c testdata/rf-dns-invalid-fallback-missing-probes.json
python3 scripts/rf_dns_runtime_smoke.py --sing-box ./dist/sing-box-linux-amd64
```

版本输出必须包含：

```text
1.14.2-rf-dns.9
```

## GitHub Release

`.github/workflows/release.yml` 是唯一发布流程。`v*` tag 会触发构建、静态配置校验、DNS runtime smoke、checksum 生成和 GitHub Release 发布。

当前 tag：

```bash
git tag v1.14.2-rf-dns.9
git push origin v1.14.2-rf-dns.9
```

发布资产：

- `sing-box-linux-amd64`
- `sing-box-linux-amd64.rf-dns.json`
- `SHA256SUMS`

## 下游使用

发布制品模式：

```bash
VERSION=v1.14.2-rf-dns.9
BASE=https://github.com/DavidYordan/routefluent-sing-box/releases/download/$VERSION

curl -L -o sing-box-linux-amd64 "$BASE/sing-box-linux-amd64"
curl -L -o sing-box-linux-amd64.rf-dns.json "$BASE/sing-box-linux-amd64.rf-dns.json"
curl -L -o SHA256SUMS "$BASE/SHA256SUMS"
sha256sum -c SHA256SUMS
chmod +x sing-box-linux-amd64
./sing-box-linux-amd64 version
```

RF 主仓库通过 `third_party/sing-box` 子模块固定此仓库 commit，并校验 release URL、manifest、二进制大小和 SHA256。主路径只接受以下明确能力：

- `upstream_anytls_client_metadata`
- `rf_dns_resolver_group`
- `rf_ingress_binding`
- `rf_dns_check_start_validation`

从子模块直接构建：

```bash
python third_party/sing-box/build_rf_sing_box.py \
  --output dist/sing-box-linux-amd64 \
  --manifest dist/sing-box-linux-amd64.rf-dns.json
```

## 兼容边界

该制品不是订阅解析兼容层，不提供自动换线路、跨 provider fallback 或数据面 direct。RF 编译器和 Deploy 路径仍会在字段、版本、manifest 或运行证据不一致时失败关闭。

生成二进制所包含的上游 sing-box 与 sing-anytls 继续适用各自许可证；本仓库负责可复现构建和 RF 窄补丁。

## 源码缓存

构建脚本把上游 checkout 保存在指定 workdir 的 `src` 目录。缓存恰好位于固定 commit 时，脚本会先将这个专用派生目录清理回该 commit，再重新应用 RF 补丁；commit 不一致或目录不是 Git checkout 时才删除并重新克隆。缓存 checkout 强制使用 LF，避免 Windows 全局 Git 配置改变制品哈希。缓存不会改变版本核验、补丁锚点校验或制品哈希要求。
