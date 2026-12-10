# 币安合约资金费率监控

Debian 13 / Ubuntu 系统的 Docker 单容器部署。有 `package-lock.json` 时前端构建优先使用 `npm ci` 以保证依赖可复现；没有 lockfile 时使用 `npm install`。安装脚本支持在项目目录运行 `bash scripts/install.sh`，也支持仓库提供的远程 `curl ... | sudo bash` 方式；首次安装只询问端口、网页账号和网页密码。

## 安装

```bash
curl -fsSL https://raw.githubusercontent.com/wuxiansheng8/bnzifeijiankong/main/scripts/install.sh | sudo bash
```

或将仓库克隆到服务器后，在仓库根目录运行：

```bash
bash scripts/install.sh
```

密码须为 8–72 字节；空密码会安全随机生成并仅在安装时回显。安装完成后打开脚本提示的 `http://服务器地址:端口`。凭据、数据库、日志与主密钥保存在本机 `data/`、`logs/`、`secrets/`，不要删除 `secrets/master.key`，否则此前加密保存的凭据无法解密。

## 升级

```bash
bn-upgrade
```

也可在仓库根目录执行 `bash scripts/upgrade.sh`。升级前自动备份 SQLite（使用 sqlite3 在线备份）、环境文件与密钥目录；升级失败会尝试回滚并恢复备份。保留最近五份备份。建议定期将 `backups/` 另行安全备份。

## 运维

```bash
docker compose ps
docker compose logs -f --tail=100
```

应用仅映射一个 HTTP 端口。生产环境建议在防火墙限制来源，并通过反向代理配置 TLS。不要公开 `.env` 或 `secrets/`。
