# IPTV管理

Windows 桌面软件，由 m3u-checker 改造。深色电视墙风格，双页签「播放频道 / 频道库」。

## 功能

**播放频道**
- 导入本地 m3u/m3u8 文件，或输入在线 m3u URL 直接拉取
- 搜索、按分组/状态筛选，台标按在线地址下载缓存显示（缺图/离线首字占位）
- 并发检测有效性（分片真实媒体验证，沿用 m3u-checker 核心）
- 删除失效/选中、导出 m3u（EXTINF 单行、地址下一行、频道间空行）
- 双击详情编辑名称/分组/台标/tvg-id/tvg-name/地址，PotPlayer 播放

**频道库**
- 本地文件 `data/channels.json`，首次运行自动生成种子库
  （565 非大陆：港澳台312/亚太168/国际85 + 129 大陆：01·央视~05·IPTV）
- 增删改频道（名称/分组/别名/台标/区域）、搜索（名称+别名）、分组筛选
- 导入/导出 channels.json、channels.txt

**图标（在线地址 + 本地缓存）**
频道库 logo 字段存在线图标地址（主力库 hotren1977/iptv-manager，UTF-8 中文原名，
方便手动编辑），如
`https://gh-proxy.com/https://raw.githubusercontent.com/hotren1977/iptv-manager/main/logo/out/凤凰中文.png`
（大陆 `logo/land/`、非大陆 `logo/out/` 是在线仓库里的结构）。
本地 `logo/` 只是扁平图标缓存目录，不需要 land/out 子目录：
程序按在线地址下载到 `logo/` 后显示，缓存命中直接用本地；
整个 `logo/` 可删，重启自动创建并重新下载。播放频道 tvg-logo 同样走缓存。
旧数据里 `logo/land|out/xxx.png` 本地相对路径会自动迁移为在线地址。

## 运行

```bash
pip install -r requirements.txt
python iptv_manager.py
```
Pillow 推荐安装（高质量缩放，jpg/webp 台标必需）；没装时自动用 tkinter 原生 PhotoImage 加载 PNG 台标，不再首字占位。

## 打包 Windows EXE

```bash
pip install requests Pillow pyinstaller
pyinstaller --onefile --windowed --name IPTVManager iptv_manager.py
# 若打包后图标仍不显示（Pillow 没被收集），用这条强制收集：
pyinstaller --onefile --windowed --name IPTVManager --collect-all PIL iptv_manager.py
```
生成的 `dist/IPTVManager.exe` 只需与 `data/` 文件夹放同一目录运行
（频道库是本地文件不打进 exe，方便增删；`logo/` 是自动生成的图标缓存，
可删，顶部统计区有诊断：缓存目录路径、已缓存张数、Pillow 是否可用）。
中文名打包 `--name IPTV管理` 也可以，个别环境对中文 exe 名兼容差，推荐英文名。
也可推到 GitHub 用 Actions 的「构建 Windows EXE」workflow 打包。
