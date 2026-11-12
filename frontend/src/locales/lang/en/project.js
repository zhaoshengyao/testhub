export default {
  project: {
    // List page
    projectManagement: 'Project Management',
    newProject: 'New Project',
    searchPlaceholder: 'Search project name',
    statusFilter: 'Status Filter',
    categoryFilter: 'Category Filter',
    categoryAll: 'All Categories',
    categoryCore: 'General',
    categoryApi: 'API Testing',
    categoryUi: 'UI Automation',
    categoryApp: 'APP Automation',
    categoryMock: 'Mock Service',
    // Type-specific fields (Plan B unified project form)
    projectType: 'Interface Type',
    uiBaseUrl: 'UI Base URL',
    mockBaseUrl: 'Mock Base URL',
    corsEnabled: 'Enable CORS',
    isPublic: 'Public Access',
    projectKey: 'Project Key',
    projectName: 'Project Name',
    description: 'Description',
    status: 'Status',
    owner: 'Owner',
    createdAt: 'Created At',
    actions: 'Actions',

    // Status
    active: 'Active',
    paused: 'Paused',
    completed: 'Completed',
    archived: 'Archived',

    // Dialog
    editProject: 'Edit Project',
    createProject: 'New Project',
    projectNamePlaceholder: 'Enter project name',
    projectDescription: 'Project Description',
    projectDescriptionPlaceholder: 'Enter project description',
    selectStatus: 'Select status',
    category: 'Category',
    selectCategory: 'Select category',
    update: 'Update',
    create: 'Create',

    // Validation
    projectNameRequired: 'Please enter project name',
    projectNameLength: 'Project name length must be between 2 and 200 characters',
    projectStatusRequired: 'Please select project status',

    // Messages
    fetchListFailed: 'Failed to fetch project list',
    updateSuccess: 'Project updated successfully',
    createSuccess: 'Project created successfully',
    updateFailed: 'Failed to update project',
    createFailed: 'Failed to create project',
    deleteConfirm: 'Are you sure to delete this project?',
    deleteSuccess: 'Project deleted successfully',
    deleteFailed: 'Failed to delete project',

    // Detail page
    projectDetail: 'Project Details',
    projectInfo: 'Project Info',
    noDescription: 'No description',
    projectMembers: 'Project Members',
    addMember: 'Add Member',
    username: 'Username',
    email: 'Email',
    role: 'Role',
    joinedAt: 'Joined At',
    removeMember: 'Remove',
    environments: 'Environments',
    addEnvironment: 'Add Environment',
    environmentName: 'Environment Name',
    baseUrl: 'Base URL',
    defaultEnvironment: 'Default Environment',
    yes: 'Yes',
    no: 'No',
    fetchDetailFailed: 'Failed to fetch project details',
    memberDeleteSuccess: 'Member deleted successfully',
    memberDeleteFailed: 'Failed to delete member'
  },
  home: {
    // Header
    user: 'User',
    logout: 'Logout',
    logoutConfirm: 'Are you sure to logout?',
    logoutSuccess: 'Logged out successfully',

    // Language
    language: {
      current: 'English',
      zhCN: '简体中文',
      en: 'English'
    },

    // Title
    title: 'TestHub Testing Platform',
    subtitle: 'All-in-One Intelligent Testing Solution',

    // Cards
    aiCaseGeneration: 'Intelligent Test Cases',
    aiCaseGenerationDesc: 'Intelligently analyze requirements, auto-generate test cases',
    testCaseManagement: 'Test Cases & Defects',
    testCaseManagementDesc: 'Full lifecycle management of test cases and defects',
    testCaseAndDefectManagement: 'Test Cases & Defects',
    testCaseAndDefectManagementDesc: 'Full lifecycle management of test cases and defects',
    apiTesting: 'API Testing',
    apiTestingDesc: 'Efficient API automation testing and management',
    uiAutomation: 'UI Automation Testing',
    uiAutomationDesc: 'Visual Web/App UI automation testing',
    dataFactory: 'Data Factory',
    dataFactoryDesc: 'Flexible test data construction and management',
    aiIntelligentMode: 'AI Exploratory Testing',
    aiIntelligentModeDesc: 'Natural language-based intelligent test execution',
    aiEvaluator: 'AI Assistant',
    aiEvaluatorDesc: 'Multi-provider smart chat',
    configCenter: 'Configuration Center',
    configCenterDesc: 'System environment, AI model and notification configuration',
    mockServer: 'Mock Server',
    mockServerDesc: 'Simulate API responses with path params, template variables and proxy forwarding',
    appAutomation: 'APP Automation',
    appAutomationDesc: 'Airtest-based Android APP automation testing',
    perfTesting: 'Performance Testing',
    perfTestingDesc: 'Locust-based API load testing',
    securityTesting: 'Security Scanning',
    securityTestingDesc: 'Semgrep/Bandit SAST, dependency CVE and secret leak scanning',
    pipeline: 'AI Test Pipeline',
    pipelineDesc: 'Requirement → Cases → Review full-chain automation',

    // Messages
    featureInDevelopment: 'Feature is under development......'
  },
  profile: {
    // Page
    title: 'Profile Settings',
    basicInfo: 'Basic Information',
    changePassword: 'Change Password',

    // Basic Info
    username: 'Username',
    email: 'Email',
    name: 'Name',
    department: 'Department',
    position: 'Position',

    // Password
    currentPassword: 'Current Password',
    newPassword: 'New Password',
    confirmPassword: 'Confirm Password',
    changePasswordButton: 'Change Password'
  }
}
