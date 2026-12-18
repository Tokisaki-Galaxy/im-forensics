# IM-Forensics (即时通讯数据取证与关系分析工具库)

针对微信 4.x、QQ NT 与 OpenCode V2 的本地数据取证、消息链路还原与关系动力学分析工具套件。

**直接读取客户端在线数据库，不生成明文副本。** 查询走自定义只读 VFS，按页
解密、按需加载，并回放 WAL 中的已提交帧，拿到的是客户端当前这一刻的数据。

## 架构说明

```text
im-forensics/
├── config.json          # [本地持久化，受 .gitignore 保护] 目录与密钥配置
├── src/im_forensics/
│   ├── config.py        # 统一配置读写 (原子替换)
│   ├── db/              # 只读在线数据库层 (核心)
│   │   ├── layout.py    # 微信/QQ 的物理页布局
│   │   ├── cipher.py    # 密钥派生、整页解密、HMAC 校验
│   │   ├── wal.py       # WAL 世代筛选与已提交帧解析
│   │   ├── vfs.py       # 按页解密的只读 VFS + LRU 页缓存
│   │   └── database.py  # 只读连接与库状态
│   ├── wechat/          # 微信取证与分析模块
│   ├── qqnt/            # QQ NT 取证与分析模块
│   └── opencode/        # OpenCode V2 会话只读检索
├── tests/               # 合成加密库测试（不依赖真实数据）
├── pyproject.toml
└── setup.cfg
```

## 安装与快速上手

```bash
pip install -e .
```

### 配置

在仓库根目录创建 `config.json`（已加入 `.gitignore`）：

```json
{
  "wechat": {
    "db_dir": "Z:\\xwechat_files\\<账号>\\db_storage",
    "key": "<64 位十六进制 passphrase>"
  },
  "qqnt": {
    "uin": 10001,
    "db_dir": "Z:\\Tencent Files\\10001\\nt_qq\\nt_db",
    "output_dir": "exports",
    "databases": {
      "nt_msg.db": {"salt": "...", "key": "..."},
      "profile_info.db": {"salt": "...", "key": "..."}
    }
  }
}
```

也可以用环境变量覆盖：`IM_FORENSICS_CONFIG`、`WECHAT_DB_DIR`、
`WECHAT_DB_KEY`。QQ 的密钥在首次运行时会自动从进程中提取并写回配置。

### 1. 微信 CLI (`wechat-cli`)

```bash
wechat-cli doctor                     # 体检在线库、密钥与 WAL
wechat-cli recent -c "张三" -n 20
wechat-cli search -c "张三" -q "合同" -C 3
wechat-cli rank -n 15
wechat-cli analyze -c "张三" -o analysis.json
wechat-cli export -c "张三" --format both
wechat-cli sns -c "张三" --download-media
wechat-cli media -c "张三" -o out/images    # 图片 .dat 解密
wechat-cli voice -c "张三" -o out/voices    # 语音 SILK 转 wav
```

`voice` 默认输出 wav，需要先 `pip install pilk`（Skype SILK 编解码绑定）。
不想装依赖时用 `--format silk`，只把微信格式还原成标准 SILK 封装，交给别的工具转码即可。

### 2. QQ NT CLI (`qqnt-cli`)

```bash
qqnt-cli doctor                       # 体检在线库、密钥与 WAL
qqnt-cli contacts
qqnt-cli recent -c "李四" -n 20
qqnt-cli analyze -c "1503896033" -o metrics.json
qqnt-cli export -c "李四" --format compact
```

### 3. OpenCode V2 CLI (`opencode-cli`)

```bash
opencode-cli sessions -n 20
opencode-cli sessions -q "项目名" --json
opencode-cli recent -s "ses_唯一前缀" -n 30
opencode-cli search -q "关键词" -C 2 -n 20
opencode-cli search -q "关键词" --role user --json
```

默认读取 `~/.local/share/opencode/opencode.db`，可用 `OPENCODE_DB` 或全局参数
`--db` 覆盖。只查询 V2 的 `session_v2`、`session_message`、`session_part`，
提取用户正文与助手可见回复，不展开推理、工具输出、账号或凭据表。子代理会话
默认不进入全局列表和检索，可通过会话 ID 单独查看。

## 开发与测试

```bash
pip install -e ".[dev]"
pytest
```

测试用独立的加密写出器合成微信与 QQ 的库文件，覆盖整页解密、密钥校验、
WAL 世代筛选、页缓存、只读约束、损坏页识别以及两个客户端的端到端查询，
不依赖任何真实聊天数据。

## 数据安全与规范

1. **零数据泄露**：`config.json`、导出的 `.xlsx`/`.csv` 以及所有 `.db`
   均已在 `.gitignore` 中屏蔽。
2. **不写源库**：微信与 QQ 使用只读 `immutable=1` 自定义 VFS；OpenCode 在线库使用 `mode=ro` 并正常读取 WAL，工具不会修改客户端数据。
3. **纯算法开源**：仓库只维护取证算法、解密解压逻辑与数据流处理管道。

## 已知限制

库文件超过 1GiB（4096 字节页下第 262145 页）后就会包含 SQLite 的锁字节页。
SQLite 核心永远不读写这一页，但库的其余部分照常可读。实测 3.2GB 的
`nt_msg.db` 能正常读出 3 万条私聊与 112 位联系人，33 张表的全表扫描全部成功。

受影响的是需要全库遍历的操作：`PRAGMA integrity_check` 会报 b-tree 重复引用，
`dbstat` 直接报 `database disk image is malformed`。这类操作依赖结构自检，
碰上被跳过的页就无法完成。日常的按联系人过滤、按时间排序、关键词检索不受影响。

因此工具不再因为库超过 1GiB 就拒绝连接，只在 `doctor` 里提示“含锁字节页”。
自检类命令失败属于 SQLite 的保留位所致，不是工具缺陷。
