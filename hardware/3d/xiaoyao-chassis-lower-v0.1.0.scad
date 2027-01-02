// ============================================================================
// 小药陪伴机器人 —— 底座下壳/底板 P-01（v0.1.0，原创大猩猩造型）
// 原创设计；内部资料，保留所有权利（A8）。单位 mm；坐标为整机坐标（x 前，y 右，z 上）。
// 说明：本文件生成底座承力底板（z 25..29），含轮拱/万向轮让位槽、电池托盘孔、
//       驱动板/MCU 铜柱孔、防跌落/前向传感器窗、线束过孔与急停安全继电器座孔。
//       侧裙外壳（可选造型）与胯部过渡罩见 xiaoyao-pelvis-cuff；本环境未安装
//       OpenSCAD，脚本未经渲染验证，请在本地 OpenSCAD 打开检查后再导出 STL。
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

        // 前向避障传感器走线孔（底板前缘附近）
        for (yy = tof_ys) {
            translate([130, yy, base_z0 - 1])
                cylinder(h = bottom_t + 3, d = 8);
        }

        // 底部防跌落传感器视窗（前后缘四角附近）
        for (xx = [-150, 150], yy = [-95, 95]) {
            translate([xx, yy, base_z0 - 1])
                cylinder(h = bottom_t + 3, d = tof_d);
        }

        // 电池托盘 4x M3 固定孔（120x60 托盘，中心 x=-45,y=0）
        for (dx = [-54, 54], dy = [-25, 25]) {
            translate([battery_x + dx, battery_y + dy, base_z0 - 1])
                cylinder(h = bottom_t + 3, d = m3_hole_d);
        }

        // 电池线/充电线过孔（托盘前侧与后侧）
        translate([battery_x + 66, 0, base_z0 - 1]) cylinder(h = bottom_t + 3, d = 14);
        translate([battery_x - 66, 20, base_z0 - 1]) cylinder(h = bottom_t + 3, d = 10);

        // 电机驱动板占用区（前右，约 85x55）4x M3 铜柱孔
        for (dx = [-38, 38], dy = [-22, 22]) {
            translate([85 + dx, 68 + dy, base_z0 - 1])
                cylinder(h = bottom_t + 3, d = m3_hole_d);
        }
        // 底盘 MCU 板（前中，约 70x50）4x M3 铜柱孔
        for (dx = [-30, 30], dy = [-20, 20]) {
            translate([48 + dx, -8 + dy, base_z0 - 1])
                cylinder(h = bottom_t + 3, d = m3_hole_d);
        }
        // 急停硬回路安全继电器座（前左，约 50x40）2x M3
        for (dx = [-20, 20]) {
            translate([40 + dx, -85, base_z0 - 1])
                cylinder(h = bottom_t + 3, d = m3_hole_d);
        }
        // 电源分配/保险/接线端子区（后左）安装孔
        for (dx = [-25, 25], dy = [-20, 20]) {
            translate([-118 + dx, -85 + dy, base_z0 - 1])
                cylinder(h = bottom_t + 3, d = m3_hole_d);
        }
        // 星型地汇接端子 M3 孔（底座后中）
        translate([-130, 0, base_z0 - 1]) cylinder(h = bottom_t + 3, d = m3_hole_d);

        // 注意：底板底面与轮组/电机支架之间留 25mm 离地间隙；
        // 电机支架独立打印件见 xiaoyao-motor-bracket；万向轮升高座见小件文件。
    }
}

chassis_plate();
