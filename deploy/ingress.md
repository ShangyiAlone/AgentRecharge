# 主机 Web 入口白名单

在使用 nftables 的 Linux 主机上，每台机器维护自己的 `/etc/agentrecharge/ingress.nft`。真实网段保存在服务器。规则按连接的源 IP 匹配，在 Docker 转发前过滤指定网卡上发往本机 Web 端口的 TCP 和 UDP 流量。

| 主机 | 允许的源地址 |
| --- | --- |
| Guardian 网关 | 网站启用 Cloudflare 代理时，填写 [Cloudflare 官方回源 IPv4 和 IPv6 网段](https://www.cloudflare.com/ips/)，以及确需直连的上游。若访客直接连接 Guardian，对这些端口启用白名单会阻止普通访客。 |
| 阿里云源站 | 填写 Guardian 回源连接实际使用的出口地址。单个 IPv4 用 `/32`，单个 IPv6 用 `/128`。 |

1. 将 `deploy/ingress-rules.nft` 安装到 `/etc/agentrecharge/ingress-rules.nft`。首次配置时，复制 `deploy/ingress.example.nft` 为 `/etc/agentrecharge/ingress.nft`。
2. 在本机配置中填入真实的入站网卡名、要保护的 Web 端口和允许的上游网段。示例地址用于说明格式。某一地址族的集合留空时，该地址族访问受保护端口会被丢弃。核对同端口的其他站点、健康探针及证书验证流量，确保管理用 SSH 端口独立于所选 Web 端口。
3. 在主机运行以下命令。第一条校验整份配置，第二条在一个事务内加载。更新网段时编辑本机配置并再次运行。

```sh
sudo nft --check --file /etc/agentrecharge/ingress.nft &&
  sudo nft --file /etc/agentrecharge/ingress.nft
sudo nft list table inet agentrecharge_ingress
```

验证正常域名访问可用，并从白名单外确认受保护端口拒绝直连。保留现有的 Caddy 来源密钥验证和云安全组规则。若主机已有开机加载的 nftables 主配置，在其末尾加入 `include "/etc/agentrecharge/ingress.nft"` 以持久化，或将上述加载命令加入已有的开机防火墙流程。Cloudflare 公布的网段有变化时应同步更新网关配置。

回退时，从开机配置移除本规则的加载项，运行 `sudo nft delete table inet agentrecharge_ingress` 即可撤销该主机上的 Web 白名单。
