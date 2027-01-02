// ============================================================================
// 小药陪伴机器人 —— 躯干外壳 P-02（v0.1.0，原创大猩猩造型）
// 原创设计；内部资料，保留所有权利（A8）。单位 mm；整机坐标（x 前，y 右，z 上）。
// 作用：宽肩桶形躯干外轮廓（z 105..330，壁厚 3）；开出腹部药仓口、胸口出声孔、
//       左肩 M260C 拾音孔、右肩急停孔/加强座、左胸配饰键孔、胸灯/OLED 窗、背部
//       维护窗、后上出风栅格、后下侧进风栅格、颈部过线孔。
// 注意：1) 外形用 hull 的椭圆截面近似，实际打印建议按 README 分前/后或左右件；
//       2) 所有开孔位置/尺寸为基线草案，待 M260C/喇叭/舵机/药盒实测后修改参数；
//       3) 已用 OpenSCAD 2021.01 渲染验证（2027-01-02；STL 不入库）。
// ============================================================================
include <common/params.scad>

module torso_outer() {
    hull() {
        ellipse_disc(torso_z0, torso_bot_rx, torso_bot_ry);
        ellipse_disc(190, torso_belly_rx, torso_ry_belly);
        ellipse_disc(300, torso_shoulder_rx, torso_shoulder_ry);
        ellipse_disc(torso_z1, torso_top_rx, torso_top_ry);
    }
}

module torso_inner() {
    hull() {
        ellipse_disc(torso_z0 + wall, torso_bot_rx - wall, torso_bot_ry - wall);
        ellipse_disc(190, torso_belly_rx - wall, torso_ry_belly - wall);
        ellipse_disc(300, torso_shoulder_rx - wall, torso_shoulder_ry - wall);
        ellipse_disc(torso_z1 - wall, torso_top_rx - wall, torso_top_ry - wall);
    }
}

module torso_shell() {
    difference() {
        union() {
            // 外壳
            torso_outer();
            // 右肩急停 Ø55 加强凸台（z 328..334）
            translate([estop_x, estop_y, torso_z1 - 2])
                cylinder(h = 6, d = estop_boss_d);
            // 左胸配饰键凸台（沿 x 轴，Ø34）
            translate([accent_x - 4, accent_y, accent_z])
                rotate([0, 90, 0]) cylinder(h = 6, d = accent_ring_od);
        }

        // 内腔
        torso_inner();

        // ---- 颈部过线/安装口 ----
        translate([0, 0, torso_z1 - 20])
            cylinder(h = 30, d = neck_hole_d);

        // ---- 腹部药仓开口（前，130 x 90 x 70 深）----
        translate([belly_x0, belly_y0, belly_z0])
            cube([belly_open_d + 20, belly_open_w, belly_open_h]);

        // ---- 胸口扬声器出声孔阵（Ø2.5，网格）----
        for (yy = [-24, -16, -8, 0, 8, 16, 24],
             zz = [-28, -20, -12, -4, 4, 12, 20]) {
            translate([80, yy, 287 + zz])  // 285..311 -> 约 z 259..311
                rotate([0, 90, 0]) cylinder(h = 70, d = 2.5);
        }

        // ---- 左肩 M260C 拾音孔（Ø3，沿 y 轴开在左肩侧/顶面）----
        for (xx = [-84, -74, -64], zz = [290, 304]) {
            translate([xx, -105, zz])
                rotate([90, 0, 0]) cylinder(h = 90, d = 3);
        }

        // ---- 右肩急停 Ø22 安装孔（竖直穿过加强座）----
        translate([estop_x, estop_y, torso_z1 - 12])
            cylinder(h = 24, d = estop_hole_d);

        // ---- 左胸配饰功能键座孔（Ø14 沿 x）----
        translate([accent_x - 10, accent_y, accent_z])
            rotate([0, 90, 0]) cylinder(h = 40, d = accent_hole_d);

        // ---- 胸口状态/充电 LED Ø4 与可选 OLED 窗口（胸右前）----
        translate([80, chest_led_y, chest_led_z])
            rotate([0, 90, 0]) cylinder(h = 50, d = 4.2);
        translate([88, chest_led_y - oled_w / 2, 300])
            cube([30, oled_w, oled_h]);  // 可选 OLED 窗（30x15，沿 x 深）

        // ---- 背部维护/调试窗（y -70..+70，z 160..300）----
        translate([-140, -70, 160])
            cube([80, 140, 140]);

        // ---- 后上出风栅格（中上背偏右，避开左肩拾音孔）----
        for (zz = [258, 266, 274, 282, 290, 298, 306]) {
            translate([-140, 0, zz])
                cube([80, 55, 3.2]);
        }

        // ---- 后下侧进风栅格（左右两侧，z 158..192）----
        for (zz = [158, 166, 174, 182, 190]) {
            translate([-50, 92, zz])  cube([70, 55, 3.2]);  // 右侧
            translate([-50, -147, zz]) cube([70, 55, 3.2]); // 左侧
        }
        // 注：长臂悬挂在 y≈±145、z 150~320，侧进风栅格实际位置需在装配时
        // 避开手臂遮挡，可按需要向后方移动（修改 x 起始值）。

        // ---- 底座走线通道过孔（躯干底 z 105 附近）----
        translate([-20, 0, torso_z0 - 2])
            cylinder(h = 14, d = 30);
        translate([-90, 60, torso_z0 - 2])
            cylinder(h = 14, d = 12);
    }
}

torso_shell();
