# HelixHarness 全域知识源登记，规则见插件 reference/domain-knowledge-protocol.md。
# 本文件随仓库提交；本机检出路径不写在这里，使用
# /helix:config --knowledge-source-path {id}=<absolute-path> 配置。
version: 1
sources:
  - id: {id}
    remote: {remote}
    ref: {ref}
    pinned_commit:
    # scope:
    #   systems: [example-service]
    required: {required}
