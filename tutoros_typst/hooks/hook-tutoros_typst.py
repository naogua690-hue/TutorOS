from PyInstaller.utils.hooks import collect_data_files

datas = collect_data_files("tutoros_typst", includes=["templates/**", "vendor/exam_zh_next/**"])
