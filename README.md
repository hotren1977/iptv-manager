# IPTV管理

Windows 桌面软件，由 m3u-checker 改造。深色电视墙风格，双页签「播放频道 / 频道库」。

## 功能

**播放频道**
- 导入本地 m3u/m3u8 文件，或输入在线 m3u URL 直接拉取
- 搜索、按分组/状态筛选，台标本地显示（缺图首字占位）
- 并发检测有效性（分片真实媒体验证，沿用 m3u-checker 核心）
- 删除失效/选中、导出 m3u（EXTINF 单行、地址下一行、频道间空行）
- 双击详情编辑名称/分组/台标/tvg-id/tvg-name/地址，PotPlayer 播放

**频道库**
- 本地文件 `data/channels.json`，首次运行自动生成种子库
  （565 非大陆：港澳台312/亚太168/国际85 + 129 国内：01·央视~05·IPTV）
- 增删改频道（名称/分组/别名/台标/区域）、搜索（名称+别名）、分组筛选
- 导入/导出 channels.json、channels.txt

**图标（本地，结构同 clashrule）**
```
logo/
  land/   国内台标
  out/    非国内台标
```
频道库 logo 字段存本地相对路径，如 `logo/out/凤凰中文.png`。

## 运行

```bash
pip install -r requirements.txt
python iptv_manager.py
```
Pillow 可选：装了显示台标缩略图，不装降级首字占位。

## 打包 Windows EXE

```bash
pip install requests Pillow pyinstaller
pyinstaller --onefile --windowed --name IPTVManager iptv_manager.py
```
生成的 `dist/IPTVManager.exe` 与 `data/`、`logo/` 文件夹放同一目录运行
（频道库和台标是本地文件，不打进 exe，方便增删）。
中文名打包 `--name IPTV管理` 也可以，个别环境对中文 exe 名兼容差，推荐英文名。
也可推到 GitHub 用 Actions 的「构建 Windows EXE」workflow 打包。
