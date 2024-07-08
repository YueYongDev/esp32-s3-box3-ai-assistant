置顶方向：研究ESP32；远程视频通话；对话机器人；
理念：创意、实用、智能、不断完善、开源、性价比
资料：
1、01-RTC项目
https://kdocs.cn/l/cqAyZ0T3Q06Y
2、01-EYE项目
https://kdocs.cn/l/cnKlFW4MNNLy
3、ESP-UFB项目
https://kdocs.cn/l/clE2dxGVhe1m
4、01-BOX项目
https://kdocs.cn/l/cnszE3iXIsN8
5、XJoyBOX项目
https://kdocs.cn/l/cdneJEZ7vWVP
6、01-RTC_LCD项目
https://kdocs.cn/l/cd9u7rxrAo0D
7、01-LCDKit项目
https://kdocs.cn/l/citfnwC04oaM
8、01-DevB_S3项目
https://kdocs.cn/l/clnHUjHVSqjR
9、01-DevB_C3项目
https://kdocs.cn/l/cnfIZNK0tIDQ
10、01-DevB_C6项目
https://kdocs.cn/l/ci4WaB0zfton

   图像翻转的话 需要修改下边几个地方就可以了
   
    esp_lcd_panel_mirror(*ret_panel, true, false);
   
    for (size_t i = 0; i < *point_num; i++)
    {
        x[i] = 240 - tp->data.coords[i].x;
        // y[i] = 320 - tp->data.coords[i].y;
        y[i] = tp->data.coords[i].y;
        if (strength)
        {
            strength[i] = tp->data.coords[i].strength;
        }
    }