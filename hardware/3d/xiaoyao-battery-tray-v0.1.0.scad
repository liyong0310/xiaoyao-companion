// ============================================================================
// 小药陪伴机器人 —— 电池托盘 + 挡块 P-06（v0.1.0，原创大猩猩造型）
// 原创设计；内部资料，保留所有权利（A8）。单位 mm；局部坐标（打印方向：底面 z=0）。
// 作用：置于底座最低层（中心 x=-45），外廓约 120 x 60 x 74（装配顶 z=103，低于 base_z1=105 留 2mm）；
//       容纳 4S/3S 锂电包 + BMS，带绑带槽、BMS 隔位、XT 插头让位与 4x M3 安装耳。电池外形/容量待选型确认。
// 注意：已用 OpenSCAD 2021.01 渲染验证（2027-01-02；STL 不入库）。
// ============================================================================
include <common/params.scad>

module battery_tray() {
    difference() {
        union() {
            translate([0, 0, 0]) rbox(battery_l, battery_w, battery_h, 8);
            // 四角 M3 安装耳（局部中心 ±62, ±32，底面贴 z=0，与 chassis-lower 孔位同源）
            for (sx = [-1, 1], sy = [-1, 1]) {
                translate([sx * battery_ear_x, sy * battery_ear_y, battery_ear_h / 2])
                    cube([battery_ear_size, battery_ear_size, battery_ear_h], center = true);
            }
        }
        // 内腔（壁厚 3，顶开口）
        translate([-(battery_l / 2 - wall), -(battery_w / 2 - wall), wall])
            cube([battery_l - 2 * wall, battery_w - 2 * wall, battery_h]);

        // 尼龙绑带槽（沿 x 两侧竖槽，2 条绑带 x 2 侧）
        for (xx = [-30, 30], sy = [-1, 1]) {
            translate([xx - 4, sy * battery_w / 2 - 4, 10])
                cube([8, 12, battery_h - 10]);
        }
        // 前端 XT30/XT60 插头让位（-x 方向，后部抽屉侧）
        translate([-battery_l / 2 - 2, -14, 25])
            cube([8, 28, 26]);
        // BMS 隔位（内部一侧小挡墙槽：开 2 个卡槽）
        for (xx = [-40, 40]) {
            translate([xx - 1.5, battery_w / 2 - 15, 3])
                cube([3, 14, battery_h - 3]);
        }
        // 温度采样/线束过孔：贯通前壁（前壁 x = battery_l/2-wall .. battery_l/2 = 57..60）
        translate([battery_l / 2 - wall - 1, 0, 20])
            rotate([0, 90, 0]) cylinder(h = wall + 4, d = 8);
        // 安装耳孔 M3（对齐耳中心；上下各多伸 1mm 贯通，避免与耳底面共面）
        for (sx = [-1, 1], sy = [-1, 1]) {
            translate([sx * battery_ear_x, sy * battery_ear_y, -1])
                cylinder(h = battery_ear_h + 2, d = m3_hole_d);
        }
    }
}

battery_tray();
