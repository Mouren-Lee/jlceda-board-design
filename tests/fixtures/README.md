# Test Fixtures

- `usb_ttl_232_485_snapshot.json`：由真实 `USB_TTL_232_485.eprj2` 工程通过
  `scripts/export_pcb_snapshot.py` 只读导出，包含 58 个器件、189 个焊盘、
  463 条走线、138 个过孔和 38 个网络。该板保留了 16 处已知角度问题，用于
  回归验证 `check_pcb_geom.py` 能稳定检出它们。
- `stm32f103c8t6_minsys_snapshot.json`：由真实
  `STM32F103C8T6_MinSys.eprj2` 工程通过 `scripts/export_pcb_snapshot.py`
  只读导出，包含 53 个器件、217 个焊盘、361 条走线、61 个过孔和 62 个网络。
- `at32f407rct7_minsys_snapshot.json`：按 `AT32F407RCT7_MinSys`
  （35 × 60 mm，4 层，含 L15/L16 内电层 20H 内缩）核心板结构生成的
  确定性离线快照夹具。

AT32 夹具可由 `python tests/fixtures/build_synthetic_fixtures.py` 重建。
