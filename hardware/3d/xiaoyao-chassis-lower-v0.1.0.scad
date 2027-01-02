// ============================================================================
// 小药陪伴机器人 —— 底座下壳/底板 P-01（v0.1.0，原创大猩猩造型）
// 原创设计；内部资料，保留所有权利（A8）。单位 mm；坐标为整机坐标（x 前，y 右，z 上）。
// 说明：本文件生成底座承力底板（z 25..29），含轮拱/万向轮让位槽、电池托盘孔、
//       驱动板/MCU 铜柱孔、前向 3 路走线孔与下视 1 路防跌落孔、线束过孔与急停安全继电器座孔。
//       电机支架见 xiaoyao-small-parts-v0.1.0.scad（P-14）；胯部过渡罩见
//       docs/design/mechanical.md（P-20，脚本后续迭代补充）；已用 OpenSCAD 2021.01 渲染验证（2027-01-02；STL 不入库），如需修改请在本地 OpenSCAD 重新渲染检查。
// ============================================================================
include <common/params.scad>

module chassis_plate() {
    difference() {
        // 底板：320 x 260，z 25..29，圆角
        translate([0, 0, base_z0])
            rprism(base_l, base_w, bottom_t, corner_r);

        // 左右轮让位/轮拱下沿（轮心 x=-15, y=±112）
        for (s = [-1, 1]) {
            translate([wheel_x, s * wheel_y, base_z0 - 2])
                rprism(92, 48, bottom_t + 4, 12);
        }

        // 前后万向轮让位槽
        translate([caster_front_x, 0, base_z0 - 2])
            rprism(caster_slot_l, caster_slot_w, bottom_t + 4, 10);
        translate([caster_rear_x, 0, base_z0 - 2])
            rprism(caster_slot_l, caster_slot_w, bottom_t + 4, 10);

        // 前向避障传感器走线孔：左右路 (135, ±90)；中路 (98, 32)
        // 均避让前万向轮槽、驱动板孔、防跌落孔、MCU 板与托盘
        for (yy = [-90, 90]) {
            translate([tof_wire_x_side, yy, base_z0 - 1])
                cylinder(h = bottom_t + 3, d = 8);
        }
        translate([tof_wire_x_center, tof_wire_y_center, base_z0 - 1])
            cylinder(h = bottom_t + 3, d = 8);

        // 底部防跌落（下视）1 路视窗/安装孔：Q27 确认下视 1 路，位于底座前部底面实体区
        // (112, -55)，避开前万向轮槽（x 102.5..157.5, y ±24）、驱动/MCU/继电器/过线孔
        translate([cliff_drop_x, cliff_drop_y, base_z0 - 1])
            cylinder(h = bottom_t + 3, d = cliff_drop_d);

        // 电池托盘 4x M3 固定孔：与 battery-tray 四角安装耳同位（局部中心 ±62, ±32）
        // 世界坐标：(17, ±32)、(-107, ±32)，均避开万向轮让位槽
        for (dx = [-battery_ear_x, battery_ear_x], dy = [-battery_ear_y, battery_ear_y]) {
            translate([battery_x + dx, battery_y + dy, base_z0 - 1])
                cylinder(h = bottom_t + 3, d = m3_hole_d);
        }

        // 电池线/充电线过孔（托盘前/后外侧，避开托盘壁、安装耳、MCU 板与万向轮槽）
        translate([battery_wire_front_x, battery_wire_front_y, base_z0 - 1])
            cylinder(h = bottom_t + 3, d = battery_wire_d);
        translate([battery_wire_rear_x, battery_wire_rear_y, base_z0 - 1])
            cylinder(h = bottom_t + 3, d = battery_wire_d);

        // 电机驱动板占用区（前右，约 85x55）4x M3 铜柱孔
        for (dx = [-38, 38], dy = [-22, 22]) {
            translate([85 + dx, 68 + dy, base_z0 - 1])
                cylinder(h = bottom_t + 3, d = m3_hole_d);
        }
        // 底盘 MCU 板（约 70x50，中心 x=63，板框 x 28..98, y -25..25；孔距 60x36）
        // 与电池托盘前壁 x=12..15 留 13mm、与安装耳最大 x=26 留 2mm、与 ToF 中心孔 (98,32) 留 3.0mm
        for (dx = [-mcu_hole_dx, mcu_hole_dx], dy = [-mcu_hole_dy, mcu_hole_dy]) {
            translate([mcu_center_x + dx, mcu_center_y + dy, base_z0 - 1])
                cylinder(h = bottom_t + 3, d = m3_hole_d);
        }
        // 急停硬回路安全继电器座（前左，约 50x40）2x M3；y=-65 避开左轮让位槽（y -136..-88）
        for (dx = [-20, 20]) {
            translate([40 + dx, relay_hole_y, base_z0 - 1])
                cylinder(h = bottom_t + 3, d = m3_hole_d);
        }
        // 电源分配/保险/接线端子区（后左）安装孔
        for (dx = [-25, 25], dy = [-20, 20]) {
            translate([-118 + dx, -85 + dy, base_z0 - 1])
                cylinder(h = bottom_t + 3, d = m3_hole_d);
        }
        // 星型地汇接端子 M3 孔（底板实体区，避开后万向轮槽与电池过孔/安装耳）
        translate([ground_star_x, ground_star_y, base_z0 - 1])
            cylinder(h = bottom_t + 3, d = m3_hole_d);

        // 注意：底板底面与轮组/电机支架之间留 25mm 离地间隙；
        // 电机支架（P-14）与万向轮升高座（P-13）见 xiaoyao-small-parts-v0.1.0.scad。
        // 电池托盘（P-06）安装耳局部坐标 (±62, ±32) 与上方孔位一一对应。
    }
}

chassis_plate();
