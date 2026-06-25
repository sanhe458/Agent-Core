import os
import asyncio
import yaml
import logging
from typing import Dict, Any, Optional
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

logger = logging.getLogger(__name__)

class ConfigChangeHandler(FileSystemEventHandler):
    """配置文件变更处理器"""

    def __init__(self, config_manager):
        self.config_manager = config_manager

    def on_modified(self, event):
        """文件修改事件（在 watchdog 的 observer 线程中执行）"""
        if not event.is_directory and event.src_path.endswith('.yaml'):
            logger.info(f"配置文件变更: {event.src_path}")
            self.config_manager._trigger_reload_threadsafe()

class ConfigManager:
    """配置管理器"""

    def __init__(self):
        self.config_dir = "config"
        self.config_files = ["config.yaml", "models.yaml"]
        self.config: Dict[str, Any] = {}
        self.observer: Optional[Observer] = None
        self.change_handler = ConfigChangeHandler(self)
        self._watching = False
        self._main_loop: Optional[asyncio.AbstractEventLoop] = None
    
    async def load(self):
        """加载配置"""
        logger.info("正在加载配置...")

        # 记录主事件循环，供 watchdog 线程回调时投递任务
        try:
            self._main_loop = asyncio.get_running_loop()
        except RuntimeError:
            self._main_loop = None
        
        # 加载主配置文件
        for config_file in self.config_files:
            file_path = os.path.join(self.config_dir, config_file)
            if os.path.exists(file_path):
                try:
                    with open(file_path, 'r', encoding='utf-8') as f:
                        config_data = yaml.safe_load(f)
                        if config_data:
                            self._merge_config(self.config, config_data)
                    logger.info(f"成功加载配置文件: {config_file}")
                except Exception as e:
                    logger.error(f"加载配置文件 {config_file} 失败: {e}")
        
        # 加载插件配置
        plugins_dir = os.path.join(self.config_dir, "plugins")
        if os.path.exists(plugins_dir):
            for plugin_name in os.listdir(plugins_dir):
                plugin_config_file = os.path.join(plugins_dir, plugin_name, "config.yaml")
                if os.path.exists(plugin_config_file):
                    try:
                        with open(plugin_config_file, 'r', encoding='utf-8') as f:
                            config_data = yaml.safe_load(f)
                            if config_data:
                                self.config.setdefault("plugins", {})
                                self.config["plugins"][plugin_name] = config_data
                        logger.info(f"成功加载插件配置: {plugin_name}")
                    except Exception as e:
                        logger.error(f"加载插件配置 {plugin_name} 失败: {e}")
        
        # 确保新数据结构存在
        if 'providers' not in self.config:
            self.config['providers'] = []
        if 'models' not in self.config:
            self.config['models'] = []
        if 'router' not in self.config:
            self.config['router'] = {}
        
        # 启动文件监控
        self.start_watching()
    
    def reload(self):
        """重新加载配置"""
        logger.info("正在重新加载配置...")
        new_config = {}
        
        # 重新加载所有配置文件
        for config_file in self.config_files:
            file_path = os.path.join(self.config_dir, config_file)
            if os.path.exists(file_path):
                try:
                    with open(file_path, 'r', encoding='utf-8') as f:
                        config_data = yaml.safe_load(f)
                        if config_data:
                            self._merge_config(new_config, config_data)
                except Exception as e:
                    logger.error(f"重新加载配置文件 {config_file} 失败: {e}")
        
        # 重新加载插件配置
        plugins_dir = os.path.join(self.config_dir, "plugins")
        if os.path.exists(plugins_dir):
            for plugin_name in os.listdir(plugins_dir):
                plugin_config_file = os.path.join(plugins_dir, plugin_name, "config.yaml")
                if os.path.exists(plugin_config_file):
                    try:
                        with open(plugin_config_file, 'r', encoding='utf-8') as f:
                            config_data = yaml.safe_load(f)
                            if config_data:
                                new_config.setdefault("plugins", {})
                                new_config["plugins"][plugin_name] = config_data
                    except Exception as e:
                        logger.error(f"重新加载插件配置 {plugin_name} 失败: {e}")
        
        # 确保新数据结构存在
        if 'providers' not in new_config:
            new_config['providers'] = []
        if 'models' not in new_config:
            new_config['models'] = []
        if 'router' not in new_config:
            new_config['router'] = {}
        
        # 替换配置
        self.config = new_config

        # 通知应用配置已更新（由 watchdog 线程调用时，需投递回主事件循环）
        if hasattr(self, 'app'):
            self._notify_app_config_updated()

    def _trigger_reload_threadsafe(self):
        """从非主线程触发配置重载，安全地投递到主事件循环"""
        if self._main_loop and self._main_loop.is_running():
            self._main_loop.call_soon_threadsafe(self._do_reload_async)
        else:
            # 没有可用的事件循环，回退到同步重载
            logger.warning("主事件循环不可用，将同步重载配置")
            self.reload()

    def _do_reload_async(self):
        """在主事件循环中调度一次异步重载"""
        if self._main_loop and self._main_loop.is_running():
            asyncio.ensure_future(self._reload_and_notify(), loop=self._main_loop)
        else:
            self.reload()

    async def _reload_and_notify(self):
        """异步重载配置并通知应用"""
        try:
            self.reload()
        except Exception as e:
            logger.error(f"异步重载配置失败: {e}")

    def _notify_app_config_updated(self):
        """安全地通知应用配置已更新（处理跨线程场景）"""
        try:
            asyncio.get_running_loop()
            # 当前在事件循环线程中，可直接调用（on_config_updated 内部会 create_task）
            self.app.on_config_updated()
        except RuntimeError:
            # 不在事件循环中（watchdog 线程），投递到主循环
            if self._main_loop and self._main_loop.is_running():
                self._main_loop.call_soon_threadsafe(self.app.on_config_updated)
            else:
                logger.warning("无法通知应用配置更新：主事件循环不可用")
    
    def start_watching(self):
        """开始监控配置文件"""
        if self._watching:
            logger.warning("配置监控已经在运行")
            return

        try:
            if os.path.exists(self.config_dir):
                # watchdog 的 Observer 基于 threading.Thread，线程终止后无法再次 start()，
                # 因此每次启动都创建新实例，避免 save() 后监控永久失效
                self.observer = Observer()
                self.observer.schedule(self.change_handler, self.config_dir, recursive=True)
                self.observer.start()
                self._watching = True
                logger.info("配置文件监控已启动")
            else:
                logger.warning(f"配置目录不存在: {self.config_dir}")
        except Exception as e:
            logger.error(f"启动配置监控失败: {e}")

    def stop_watching(self):
        """停止监控配置文件"""
        if not self._watching:
            return

        try:
            if self.observer:
                self.observer.stop()
                self.observer.join(timeout=5)
            self._watching = False
            logger.info("配置文件监控已停止")
        except Exception as e:
            logger.error(f"停止配置监控失败: {e}")
    
    def get(self, key: str = None, default=None) -> Any:
        """获取配置值"""
        if key is None:
            return self.config
        
        keys = key.split('.')
        value = self.config
        
        for k in keys:
            if isinstance(value, dict) and k in value:
                value = value[k]
            else:
                return default
        
        return value
    
    def _merge_config(self, target: Dict[str, Any], source: Dict[str, Any]):
        """合并配置"""
        for key, value in source.items():
            if key in target and isinstance(target[key], dict) and isinstance(value, dict):
                self._merge_config(target[key], value)
            else:
                target[key] = value
    
    async def save(self, new_config: Dict[str, Any]):
        """保存配置到文件"""
        # 停止监控，避免保存时触发重载
        self.stop_watching()
        
        try:
            # 分离配置到不同文件
            core_config = {
                "core": new_config.get("core", {}),
                "webui": new_config.get("webui", {}),
                "plugins": new_config.get("plugins", {}),
                "providers": new_config.get("providers", []),
                "models": new_config.get("models", []),
                "router": new_config.get("router", {}),
                "personality": new_config.get("personality", {})
            }
            
            models_config = {
                "ai_providers": new_config.get("ai_providers", []),
                "routers": new_config.get("routers", [])
            }
            
            # 保存config.yaml
            config_yaml_path = os.path.join(self.config_dir, "config.yaml")
            with open(config_yaml_path, 'w', encoding='utf-8') as f:
                yaml.dump(core_config, f, allow_unicode=True, default_flow_style=False)
            
            # 保存models.yaml
            models_yaml_path = os.path.join(self.config_dir, "models.yaml")
            with open(models_yaml_path, 'w', encoding='utf-8') as f:
                yaml.dump(models_config, f, allow_unicode=True, default_flow_style=False)
            
            # 更新内存中的配置
            self.config = new_config
            logger.info("配置保存成功")
            
        except Exception as e:
            logger.error(f"保存配置失败: {e}")
            raise
        finally:
            # 重新启动监控
            self.start_watching()
            # 通知应用配置已更新
            if hasattr(self, 'app'):
                self.app.on_config_updated()