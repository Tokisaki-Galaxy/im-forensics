# 微信本地数据提取与关系动力学分析工具 (WeChat Tools)

直接读取微信 4.x 在线数据目录 `xwechat_files/<账号>/db_storage`，按页解密、
按需加载，不生成明文副本。支持聊天记录检索、关系动力学量化分析、朋友圈导出
与 .dat 图片解密。

---

## 常用命令速查

```bash
# 1. 体检：校验密钥、打印各库页数与 WAL 状态
wechat-cli doctor

# 2. 首次配置密钥（写入 config.json，之后无需重复）
wechat-cli doctor --set-key <64 位十六进制>

# 3. 查看与某个联系人的最近 20 条消息
wechat-cli recent -c "王韵怡" -n 20

# 4. 检索聊天关键词，并显示命中消息的前后 3 条上下文
wechat-cli search -c "刘雅轩" -q "不婚主义" -C 3

# 5. 统计全库私聊联系人消息总量排行榜（前 15 名）
wechat-cli rank -n 15

# 6. 关系动力学指标
wechat-cli analyze -c "王亦然"

# 7. 导出结构化聊天记录（xlsx / compact，可同时输出）
wechat-cli export -c "杜晨晓" --format compact

# 8. 导出朋友圈为离线网页，自动解密图片与视频
wechat-cli sns -c "王韵怡" --download-media
```

---

## 目录与模块职责

```text
im_forensics/wechat/
├── cli.py                     # 命令行入口 (doctor/export/recent/search/analyze/rank/sns/media)
├── db.py                      # WeChatStore：在线库集合、密钥预热与只读连接
├── common/
│   ├── config.py              # 目录/密钥解析，账号目录自动探测
│   ├── contact_resolver.py    # 联系人索引构建与模糊解析
│   ├── db_locator.py          # db_storage 定位
│   └── time_utils.py          # 时区与日期边界
├── crypto/
│   ├── wcdb_decompress.py     # WCDB zstd 文本解压
│   ├── isaac64.py             # ISAAC-64 流密码（朋友圈媒体）
│   └── media_decrypt.py       # CDN 媒体解密
├── chat/                      # 消息拉取、指标、紧凑化与 Excel 导出
├── media/                     # 图片消息与 .dat 解密
└── sns/                       # 朋友圈解析与离线 HTML 渲染
```

---

## 底层机制

1. **标准 SQLCipher 4**
   每页 `[密文 4016][IV 16][HMAC-SHA512 64]`，首页在密文前多 16 字节 salt，
   库头 byte 20 为 80（保留区）。密钥派生为
   `PBKDF2-SHA512(passphrase, salt, 256000)`，再派生 MAC key。

2. **不落副本**
   连接使用只读 `immutable=1` 挂载自定义 VFS，查询触达哪一页才解密哪一页；
   打开一个 300MB 分卷只花几毫秒，不会写出任何 `.db` 副本。

3. **WAL 新鲜度**
   客户端运行时最新提交常留在 `-wal` 中。工具只接受 salt 与 WAL 头一致的
   世代，逐帧校验 HMAC 后按 SQLite 语义回放，读到的是当前已提交状态。

4. **密钥来源**
   微信 4.x 全部库共享同一把 32 字节 passphrase。工具不负责注入提取，需把
   密钥写入 `config.json` 的 `wechat.key`，或设置 `WECHAT_DB_KEY`。

---

## Python 调用示例

```python
from im_forensics.wechat.chat.service import ChatExportService

service = ChatExportService()  # 自动定位 db_storage 并读取配置密钥
profile, messages = service.fetch_messages("王韵怡", limit=20)
for message in messages:
    print(f"[{message['time_str']}] {message['sender_name']}: {message['content']}")
```
