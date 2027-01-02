// ============================================================================
// 小药陪伴机器人 —— 头部外壳 P-03（v0.1.0，原创大猩猩造型）
// 原创设计；内部资料，保留所有权利（A8）。单位 mm；整机坐标（x 前，y 右，z 上）。
// 作用：圆润穹顶头壳（180x200x170，z 325..495）+ 宽厚眉骨 + 宽鼻口鼻 + 小圆耳
//       + 前方 ±100° 环抱面罩开口；头壳固定不随云台转动，内部容纳面部云台。
// 注意：1) 面罩带为独立件（xiaoyao-visor-band）；2) 耳/眉骨/口鼻为造型特征，
//       实拍视场需打样确认；3) 毛簇浅浮雕可在 v0.2 用参数化纹样补充；
//       4) 已用 OpenSCAD 2021.01 渲染验证（2027-01-02；STL 不入库）。
// ============================================================================
include <common/params.scad>

module ellipsoid(cx, cy, cz, rx, ry, rz) {
    translate([cx, cy, cz]) scale([rx, ry, rz]) sphere(r = 1);
}

module head_shell() {
    difference() {
        union() {
            // 头壳主体（椭球外廓）
            ellipsoid(head_cx, head_cy, head_cz, head_rx, head_ry, head_rz);

            // 宽厚眉骨（面罩上方，前突）
            ellipsoid(52, 0, 452, 28, 84, 13);

            // 宽平口鼻部（面罩下方，前突至约 x=100）
            ellipsoid(56, 0, 356, 44, 62, 30);

            // 鼻部隆起
            ellipsoid(95, 0, 368, 10, 18, 9);

            // 两侧小圆耳（大猩猩特征：小圆耳；y=±94，z=405）
            for (s = [-1, 1]) {
                translate([0, s * 94, 405])
                    rotate([90, 0, 0]) cylinder(h = 22, d = 46, center = true);
            }
        }

        // 内腔（壁厚 3）
        ellipsoid(head_cx, head_cy, head_cz,
                  head_rx - wall, head_ry - wall, head_rz - wall);

        // 环抱式面罩开口：z 380..445，前方 ±100°，半径 60..130
        rotate([0, 0, -visor_arc / 2])
            rotate_extrude(angle = visor_arc)
                translate([60, visor_z0]) square([70, visor_z1 - visor_z0]);

        // 颈部过线/安装口（底部，与躯干/面部云台共用 neck_hole_d = Ø100）
        translate([0, 0, 312])
            cylinder(h = 32, d = neck_hole_d);

        // 鼻孔（2x Ø4.5 沿 x 方向浅孔）
        for (yy = [-6.5, 6.5]) {
            translate([90, yy, 364])
                rotate([0, 90, 0]) cylinder(h = 14, d = 4.5);
        }

        // 温和嘴线（浅椭圆凹槽）
        ellipsoid(94, 0, 341, 4.5, 22, 2.2);

        // 耳内凹陷（Ø14 浅窝）
        for (s = [-1, 1]) {
            translate([0, s * 101, 405])
                rotate([90, 0, 0]) cylinder(h = 10, d = 14, center = true);
        }
    }
}

head_shell();
