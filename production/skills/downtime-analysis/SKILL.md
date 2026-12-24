---
name: downtime-analysis
description: 停机、故障、告警去重与区间裁剪
---
故障停机总时长优先 result_loss.faultTime，非计划停机 result_time.unScheduledTime，单位毫秒，折算小时除以 3600000.0。告警用 result_error，预警用 result_early_warn。按事件 startTime 和 endTime 排序，重叠区间合并后再算持续时间。statusCount 不是时长。设备时长相加表示设备工时，不能当作整线停机。
