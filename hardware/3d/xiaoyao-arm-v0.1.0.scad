// ============================================================================
// 小药陪伴机器人 —— 长臂 P-19（v0.1.0，原创大猩猩造型）
// 原创设计；内部资料，保留所有权利（A8）。单位 mm；局部坐标：肩部原点 (0,0,0)，
// 手臂沿 -z 垂下（装配时位于躯干两侧 y≈±145，z 150~320）。
// 作用：宽肩 + 长臂静态装饰/配饰壳体（肩帽 + 上臂 + 前臂 + 圆润手部），轻量化中空，
//       2x M3 固定在躯干肩部加强座；不遮挡轮组/腹部药仓/急停/进风。左右对称
//       （导出镜像或旋转即可）。
// 注意：1) 非关节活动件；2) 壁厚 2.5 / 肋板或 15~20% 填充，单臂约 0.1~0.15kg；
//       3) 可做轻微左右手造型差异（原创）；4) 本环境未安装 OpenSCAD，未经渲染验证。
// ============================================================================
include <common/params.scad>

module arm_solid() {
    // 肩帽（椭球）
    translate([0, 0, -20]) scale([30, 28, 32]) sphere(r = 1);
    // 上臂（hull 圆柱/球过渡）
    hull() {
        translate([0, 0, -25]) sphere(r = 26);
        translate([6, 0, -95]) sphere(r = 23);
    }
    // 前臂
    hull() {
        translate([6, 0, -95]) sphere(r = 23);
        translate([16, 0, -155]) sphere(r = 21);
    }
    // 手部（圆润）
    hull() {
        translate([16, 0, -155]) sphere(r = 21);
        translate([22, 0, -180]) scale([26, 24, 22]) sphere(r = 1);
    }
    // 三个圆润指节
    for (yy = [-12, 0, 12]) {
        translate([24, yy, -190]) scale([9, 6, 11]) sphere(r = 1);
    }
}

module arm_hollow() {
    // 内部中空腔（保留壁厚约 2.5）
    translate([0, 0, -180]) scale([22, 16, 26]) sphere(r = 1);
    hull() {
        translate([0, 0, -35]) sphere(r = 21);
        translate([6, 0, -95]) sphere(r = 18);
    }
    hull() {
        translate([6, 0, -95]) sphere(r = 18);
        translate([16, 0, -155]) sphere(r = 16);
    }
}

module arm() {
    difference() {
        arm_solid();
        arm_hollow();
        // 肩部 2x M3 固定孔（用于固定在躯干肩部加强座）
        for (yy = [-12, 12]) {
            translate([0, yy, -8]) rotate([0, 0, 0]) cylinder(h = 30, d = m3_hole_d, center = true);
        }
        // 指缝
        for (yy = [-6, 6]) {
            translate([24, yy, -194]) rotate([0, 90, 0]) cylinder(h = 30, d = 3, center = true);
        }
    }
}

arm();
