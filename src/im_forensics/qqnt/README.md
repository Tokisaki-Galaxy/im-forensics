# QQ NT 本地数据提取与关系动力学分析工具 (QQ NT Tools)

直接读取正在运行的 QQ NT 在线数据库（`nt_msg.db`、`profile_info.db`），
按页解密、按需加载，不生成明文副本。支持聊天记录检索、联系人解析与关系
动力学量化分析。

---

## 常用命令速查

```bash
# 1. 体检：打印账号、库大小、页数、WAL 状态与私聊规模
qqnt-cli doctor

# 2. 查看所有存在私聊记录的联系人
qqnt-cli contacts

# 3. 查看与某个联系人的最近 20 条私聊消息
qqnt-cli recent -c "张秀峰" -n 20

# 4. 检索聊天关键词，并显示命中消息的前后 2 条上下文
qqnt-cli search -c "张秀峰" -q "作业" -C 2

# 5. 统计全库私聊联系人消息总量排行榜（前 15 名）
qqnt-cli rank -n 15

# 6. 关系动力学指标（条数比、字数比、回复延迟、追发频率等）
qqnt-cli analyze -c "1503896033" -o "analysis_reports/data/agent1_metrics.json"

# 7. 导出结构化聊天记录（compact / csv / jsonl）
qqnt-cli export -c "张秀峰" --format compact -o "exports/zhangxiufeng.txt"
```

---

## 目录与模块职责

```text
im_forensics/qqnt/
├── cli.py                     # 命令行入口 (doctor/contacts/recent/search/rank/analyze/export)
├── db.py                      # QQStore：在线库集合与只读连接
├── common/
│   ├── config.py              # 账号、路径与每库密钥（salt 绑定）
│   ├── contact_resolver.py    # profile_info.db 联系人昵称/备注映射
│   ├── db_locator.py          # QQ NT 数据目录探测
│   └── time_utils.py          # 时间戳格式化
├── crypto/
│   ├── key_extractor.py       # Windows 进程内存只读扫描 + HMAC 校验
│   └── proto_parser.py        # 40800 Protobuf 消息体轻量 Wire 解析
└── chat/
    ├── service.py             # 私聊检索、上下文、排行榜与关系动力学
    └── excel_writer.py        # 文本/CSV/JSONL 导出
```

---

## 底层机制

1. **1024 字节私有头**
   QQ NT 的库文件在标准 SQLCipher 页面前有 1024 字节私有头，SQLCipher
   无法直接识别。`PageLayout(header_size=1024)` 让 VFS 在读页时自动跳过。

2. **每页 48 字节保留区**
   非首页结构为 `[密文 4048][IV 16][HMAC-SHA1 20][12 字节元数据]`；首页在
   密文前多 16 字节 salt。库头 byte 20 写的是 80，与真实保留区不同，解密
   必须按 48 切片，不能照抄头部字段。

3. **密钥与 salt 绑定**
   每个库有独立 salt 与密钥，写入 `config.json` 时同时记录 salt。salt 变化
   说明库被重建，旧密钥会被自动判定失效并触发重新提取。

4. **只读在线读取**
   查询走 `im_forensics.db` 的自定义 VFS，只解密实际命中的页；WAL 中的已
   提交帧在用户态回放，因此读到的是客户端当前这一刻的数据。

   消息方向取自 `40013`：`0` 是收到，`1`、`2`、`4`、`5` 是本人发送，`3` 是
   系统提示。发送者 UIN 也对得上时优先用它判定，`40013 = 3` 的消息标记为
   系统消息，不计入发言量与节奏统计。真实库实测分布为 `0` 两万条、`1` 与 `2`
   共一万四千条、`4` 与 `5` 共七百条、`3` 八十余条，与上述口径一致。

5. **锁字节页限制**
   `nt_msg.db` 超过 1GiB（第 262145 页）后会包含 SQLite 的锁字节页。SQLite
   核心永远不读写这一页，库的其余部分照常可读，连接也不会被拒绝。实测 3.2GB
   的库能读出 3 万条私聊与 112 位联系人，33 张表的全表扫描全部成功。

   受影响的是需要全库遍历的操作：`PRAGMA integrity_check` 会报 b-tree 重复
   引用，`dbstat` 报 `database disk image is malformed`。日常的按联系人过滤、
   排序与关键词检索不受影响。`doctor` 会在状态列提示这一风险。

---

## Python 调用示例

```python
from im_forensics.qqnt.common.contact_resolver import QQContactResolver
from im_forensics.qqnt.chat.service import QQChatService
from im_forensics.qqnt.db import QQStore

store = QQStore.from_config()
service = QQChatService(store, QQContactResolver(store))

for message in service.get_recent(1503896033, limit=20):
    print(f"[{message.time_str}] {message.sender_name}: {message.display_text}")

metrics = service.analyze_relationship(1503896033)
print(metrics["volume_metrics"]["message_ratio"])
```
