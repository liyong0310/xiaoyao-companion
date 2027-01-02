// ============================================================================
// 小药陪伴机器人 —— ESP32 + 光耦隔离继电器仓体/盖 P-07（v0.1.0，原创大猩猩造型）
// 原创设计；内部资料，保留所有权利（A8）。单位 mm；局部坐标（打印方向：底面 z=0）。
// 作用：置于躯干后右下（独立小仓），外廓约 75 x 65 x 53（壁厚 3）；天线窗、USB/BOOT
//       调试窗、Ø8 走线孔、4x M3 铜柱；盖板与触点侧隔离标识。
// 注意：1) ESP32/继电器模块尺寸待选型（B9）；2) 触点侧仅无源干接点并接 Jetson
//       电源键、不共地直连（已定红线）；3) 本环境未安装 OpenSCAD，脚本未经渲染验证。
// ============================================================================
include <common/params.scad>

part = "both"; // "box" | "lid" | "both"

module esp_box() {
    difference() {
        union() {
            rbox(esp_bay_l, esp_bay_w, esp_bay_h, 6);
            // 四角 M3 安装耳（底部，底面贴 z=0；局部中心 ±39.5, ±34.5，与孔位同中心）
            for (sx = [-1, 1], sy = [-1, 1]) {
                translate([sx * esp_ear_x, sy * esp_ear_y, esp_ear_h / 2])
                    cube([esp_ear_size, esp_ear_size, esp_ear_h], center = true);
            }
        }
        // 内腔（壁厚 3，顶开口）
        translate([-(esp_bay_l / 2 - wall), -(esp_bay_w / 2 - wall), wall])
            cube([esp_bay_l - 2 * wall, esp_bay_w - 2 * wall, esp_bay_h + 2]);
        // 天线窗（后壁上方长槽，PETG 透波，远离金属/电池）
        translate([-esp_bay_l / 2 - 2, -18, esp_bay_h - 18])
            cube([8, 36, 10]);
        // USB/BOOT 调试窗（右侧壁）
        translate([8, esp_bay_w / 2 - 4, 12])
            cube([22, 10, 12]);
        // 走线孔：电源入/出 Ø8（后壁下方）、继电器触点对 Ø8（另一侧）
        translate([-esp_bay_l / 2 - 2, 16, 14])
            rotate([0, 90, 0]) cylinder(h = 10, d = 8);
        translate([-esp_bay_l / 2 - 2, -10, 14])
            rotate([0, 90, 0]) cylinder(h = 10, d = 8);
        // 4x M3 铜柱孔（ESP32 与继电器模块安装位，占位）
        for (xx = [-20, 20], yy = [-16, 16]) {
            translate([xx, yy, 0]) cylinder(h = 6, d = m3_hole_d);
        }
        // 底部 M3 安装耳孔（对齐耳中心；上下各多伸 1mm 贯通）
        for (sx = [-1, 1], sy = [-1, 1]) {
            translate([sx * esp_ear_x, sy * esp_ear_y, -1])
                cylinder(h = esp_ear_h + 2, d = m3_hole_d);
        }
    }
}

module esp_lid() {
    difference() {
        rbox(esp_bay_l + 4, esp_bay_w + 4, 3, 6);
        // 散热/走线小槽（非天线区）
        for (yy = [-18, -12, -6]) {
            translate([-15, yy - 1.5, -1]) cube([30, 3, 5]);
        }
        // 4x M3 螺钉孔
        for (sx = [-1, 1], sy = [-1, 1]) {
            translate([sx * (esp_bay_l / 2 - 2), sy * (esp_bay_w / 2 - 2), -1])
                cylinder(h = 6, d = m3_hole_d);
        }
    }
}

if (part == "box" || part == "both") esp_box();
if (part == "lid" || part == "both") {
    if (part == "both") translate([0, 85, 0]) esp_lid(); else esp_lid();
}
