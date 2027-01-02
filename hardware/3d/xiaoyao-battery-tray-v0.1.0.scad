// ============================================================================
// 小药陪伴机器人 —— 电池托盘 + 挡块 P-06（v0.1.0，原创大猩猩造型）
// 原创设计；内部资料，保留所有权利（A8）。单位 mm；局部坐标（打印方向：底面 z=0）。
// 作用：置于底座最低层（中心 x=-45），外廓约 120 x 60 x 80；容纳 4S/3S 锂电包 + BMS，
//       带绑带槽、BMS 隔位、XT 插头让位与 4x M3 安装耳。电池外形/容量待选型确认。
// 注意：本环境未安装 OpenSCAD，脚本未经渲染验证。
// ============================================================================
include <common/params.scad>

module battery_tray() {
    difference() {
        union() {
            translate([0, 0, 0]) rbox(battery_l, battery_w, battery_h, 8);
            // 四角 M3 安装耳
            for (sx = [-1, 1], sy = [-1, 1]) {
                translate([sx * (battery_l / 2), sy * (battery_w / 2 + 5), 4])
                    cube([16, 12, 6], center = true);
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
        // 温度采样/线束过孔
        translate([battery_l / 2 - 20, 0, 20])
            rotate([0, 90, 0]) cylinder(h = 12, d = 8);
        // 安装耳孔 M3
        for (sx = [-1, 1], sy = [-1, 1]) {
            translate([sx * (battery_l / 2), sy * (battery_w / 2 + 6), 7])
                cylinder(h = 12, d = m3_hole_d, center = true);
        }
    }
}

battery_tray();
