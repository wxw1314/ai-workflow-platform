# 服务器部署指南

## 前置要求

- 服务器已安装 Docker Engine（非 Docker Desktop）
- 域名 DNS 已解析到服务器 IP（需要两条 A 记录）：
  - `your-domain.com` → 服务器 IP
  - `adminer.your-domain.com` → 服务器 IP

---

## 一、上传代码

在本地项目根目录执行，将代码同步到服务器（跳过 `.gitignore` 中的文件）：

```bash
rsync -av --exclude=".git/" --filter=":- .gitignore" ./ root@your-server:/root/app/
```

---

## 二、配置环境变量

登录服务器，进入项目目录，复制模板并填写真实值：

```bash
ssh root@your-server
cd /root/app

cp .env.production.example .env
nano .env   # 或用 vim
```

**必填项检查清单：**

| 变量 | 说明 |
|------|------|
| `DOMAIN` | 你的域名，如 `example.com` |
| `SECRET_KEY` | 随机值，用下方命令生成 |
| `POSTGRES_PASSWORD` | 数据库密码，随机值 |
| `FIRST_SUPERUSER` | 管理员邮箱 |
| `FIRST_SUPERUSER_PASSWORD` | 管理员初始密码 |
| `DASHSCOPE_API_KEY` | 阿里云 DashScope Key |
| `DASHSCOPE_WORKSPACE_ID` | DashScope Workspace ID |
| `MILVUS_URI` | Milvus 服务地址 |
| `BAIYOU_API_KEY` | 百优 API Key |
| `BAIYOU_BASE_URL` | 百优接口地址 |
| `BAIYOU_MODEL` | 使用的模型名称 |

生成随机密钥：

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

---

## 三、构建并启动

```bash
cd /root/app

# 构建镜像（首次较慢，包含前端构建）
docker compose -f compose.yml -f compose.deploy.yml build

# 初始化数据库（建表 + 创建超级管理员）
docker compose -f compose.yml -f compose.deploy.yml run --rm backend bash scripts/prestart.sh

# 后台启动所有服务
docker compose -f compose.yml -f compose.deploy.yml up -d
```

---

## 四、验证

```bash
# 查看各服务状态
docker compose -f compose.yml -f compose.deploy.yml ps

# 查看 backend 日志
docker compose -f compose.yml -f compose.deploy.yml logs -f backend
```

正常后访问：
- 应用：`https://your-domain.com`
- API 文档：`https://your-domain.com/docs`
- Adminer（数据库管理）：`https://adminer.your-domain.com`

---

## 五、更新部署

代码有变更时：

```bash
# 本地重新同步代码
rsync -av --exclude=".git/" --filter=":- .gitignore" ./ root@your-server:/root/app/

# 服务器上重新构建并重启
ssh root@your-server "cd /root/app && \
  docker compose -f compose.yml -f compose.deploy.yml build && \
  docker compose -f compose.yml -f compose.deploy.yml up -d"
```

如果有数据库迁移：

```bash
docker compose -f compose.yml -f compose.deploy.yml run --rm backend bash scripts/prestart.sh
```

---

## 注意

- `.env` 文件含密钥，不要提交到 git，`.gitignore` 已排除
- Milvus 如果也跑在同一台服务器，需要单独部署，本项目不包含 Milvus 的 compose 配置
- Let's Encrypt 证书自动申请，首次启动需要域名 DNS 已生效
