from fontTools.ttLib import TTFont
# 加载WOFF文件
font = TTFont('e3dfe524.woff')
# 保存为XML文件
font.saveXML('output.xml')