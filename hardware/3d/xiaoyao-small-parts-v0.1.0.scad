// ============================================================================
// 小药陪伴机器人 —— 小件合集（v0.1.0，原创大猩猩造型）
// 原创设计；内部资料，保留所有权利（A8）。单位 mm；局部坐标（各件底面 z=0）。
// 包含：万向轮升高座（P-13）、电机支架（P-14）、配饰功能键石扣环/帽（P-10）、
//       胸口 LED 导光座、线夹；并排渲染便于分别导出。
// 注意：尺寸为基线草案，待万向轮/电机/按钮选型实测后修改；已用 OpenSCAD 2021.01 渲染验证（2027-01-02；STL 不入库）。
// ============================================================================
include <common/params.scad>

// ---- P-13 万向轮升高座：60x50x30，中心 Ø16 轴孔，4x M4 固定 ----
module caster_riser() {
    difference() {
        rbox(60, 50, 30, 8);
        translate([0, 0, -1]) cylinder(h = 34, d = 16);
        for (sx = [-1, 1], sy = [-1, 1]) {
            translate([sx * 20, sy * 16, -1]) cylinder(h = 34, d = 4.5);
        }
    }
}

// ---- P-14 电机支架：L 形，夹持 37GB 级减速电机（Ø37 占位） ----
// 电机轴线沿 y：立板位于 XZ 平面（厚度沿 y），Ø37 夹持孔沿 y 贯穿立板；
// 底板与立板底面均贴 z=0（无负 z 部分）。
module motor_bracket() {
    difference() {
        union() {
            // 底板 70(x) x 40(y) x 4：x -35..35, y -20..20, z 0..4
            translate([-35, -20, 0]) cube([70, 40, 4]);
            // 立板位于 XZ 平面（厚 4 沿 y）：x -30..30, y -20..-16, z 4..50
            translate([-30, -20, 4]) cube([60, 4, 46]);
            // 两块加强筋（底板与立板之间）
            translate([-30, -16, 4]) cube([4, 16, 20]);
            translate([26, -16, 4]) cube([4, 16, 20]);
        }
        // 电机夹持孔（Ø37 占位，轴线沿 y，贯穿 XZ 立板；孔上下/左右留 >=3.5mm 壁厚）
        translate([0, -18, 28]) rotate([90, 0, 0]) cylinder(h = 24, d = 37, center = true);
        // 立板 4x M3 固定/卡箍孔（沿 y 贯穿立板；x=±22，下排 z=14 螺钉头与加强筋内侧 |x|=26 留 0.8mm 不重叠）
        for (xx = [-22, 22], zz = [14, 40]) {
            translate([xx, -18, zz]) rotate([90, 0, 0]) cylinder(h = 24, d = m3_hole_d, center = true);
        }
        // 底板 4x M3 固定孔（沿 z 贯穿底板；x=±20 使 M3 螺钉头与加强筋留 >=2.8mm 间隙）
        for (xx = [-20, 20], yy = [-12, 12]) {
            translate([xx, yy, -1]) cylinder(h = 8, d = m3_hole_d);
        }
    }
}

// ---- P-10 配饰功能键（原创石扣/骨环，Ø34 环 + Ø14 按键位） ----
module accessory_bezel() {
    difference() {
        translate([0, 0, 0]) cylinder(h = 8, d = accent_ring_od);
        translate([0, 0, -1]) cylinder(h = 12, d = accent_hole_d);
        // 环面 4 个装饰刻槽（原创几何纹，非任何 IP 标志）
        for (a = [0, 90, 180, 270]) {
            rotate([0, 0, a + 45]) translate([12, 0, 6.5])
                rotate([0, 90, 0]) cylinder(h = 6, d = 2, center = true);
        }
    }
}

module accessory_cap() {
    // 中央按键帽（Ø14，高 5），可选打印或配金属帽
    difference() {
        cylinder(h = 5, d = 14);
        translate([0, 0, 2]) cylinder(h = 4, d = 10);
    }
}

// ---- 胸口 LED 导光座（Ø16/Ø4） ----
module chest_led_bezel() {
    difference() {
        cylinder(h = 5, d = 16);
        translate([0, 0, -1]) cylinder(h = 8, d = 4.2);
    }
}

// ---- 简易线夹（可选），底面贴 z=0 ----
// 线槽中心 (y=2.5, z=8)、Ø6，顶面 z=9 处开口约 5.66mm；M3 孔 y=-5.5，边距 1.9mm、与线槽壁 3.4mm
module cable_clip() {
    difference() {
        translate([0, 0, 4.5]) cube([18, 18, 9], center = true);  // x ±9, y ±9, z 0..9
        // 线槽（沿 x 贯通，Ø6，中心 (y=2.5, z=8)，顶部开口）
        translate([0, 2.5, 8]) rotate([0, 90, 0]) cylinder(h = 20, d = 6, center = true);
        // M3 固定孔（沿 z 贯通，y=-5.5）
        translate([0, -5.5, -1]) cylinder(h = 11, d = 3.2);
    }
}

// ---- 排版：并排渲染 ----
translate([0, 0, 0])    caster_riser();
translate([110, 0, 0])  motor_bracket();
translate([0, 90, 0])   accessory_bezel();
translate([55, 90, 0])  accessory_cap();
translate([95, 90, 0])  chest_led_bezel();
translate([140, 90, 0]) cable_clip();
